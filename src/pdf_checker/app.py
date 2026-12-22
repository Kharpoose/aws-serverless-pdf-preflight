"""PDF checker Lambda.

Step 3: a PDF that lands under uploads/ reaches this function through an SQS
queue. The function reads it, applies the preflight rules (rules.py), saves the
result in DynamoDB and moves the file to processed/ or rejected/.

A PDF that breaks a rule, even one that can't be opened, is a normal result:
"rejected". Only unexpected errors are retried and end up in the DLQ.
"""
import io
import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import unquote_plus

import boto3
from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError

import rules

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Created once per execution environment (on a cold start) and reused by
# every warm invocation that follows, instead of being rebuilt on each call.
s3 = boto3.client("s3")
table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])

UPLOAD_PREFIX = "uploads/"

# PDF page sizes are stored in points: 1 point = 1/72 inch = 25.4/72 mm.
MM_PER_POINT = 25.4 / 72


def points_to_mm(value):
    return round(float(value) * MM_PER_POINT, 1)


def read_pdf_info(pdf_bytes):
    """Return the page count and the size of every page in millimetres."""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        if reader.is_encrypted:
            return {"readable": True, "encrypted": True}

        pages = []
        for number, page in enumerate(reader.pages, start=1):
            # The TrimBox is the size after cutting. A press-ready A4 file is
            # larger than A4 because of bleed and crop marks, so the MediaBox
            # would be wrong. pypdf falls back to it if there is no TrimBox.
            box = page.trimbox
            pages.append({
                "page": number,
                "widthMm": points_to_mm(box.width),
                "heightMm": points_to_mm(box.height),
                "rotation": page.rotation,  # 0, 90, 180 or 270 degrees
            })
    except DependencyError:
        # With AES-256 encryption pypdf needs the "cryptography" package just to
        # open the file. Encrypted files are rejected anyway, so instead of adding
        # that package, treat its absence as the answer.
        return {"readable": True, "encrypted": True}
    except PyPdfError as error:
        # Only pypdf's own errors mean "bad PDF". Anything else (out of memory,
        # a bug in our code) is not the file's fault and must not reject it.
        logger.warning("Unreadable PDF: %s: %s", type(error).__name__, error)
        return {"readable": False}

    return {"readable": True, "encrypted": False, "pageCount": len(pages), "pages": pages}


def save_result(key, etag, info, status, violations):
    """Write the result. The same file with the same content has the same key
    (fileKey + etag), so processing it twice overwrites one item instead of
    creating a second one. That makes the write idempotent."""
    item = {
        "fileKey": key,
        "etag": etag,
        "status": status,
        "violations": violations,
        "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if info.get("pages"):
        item["pageCount"] = info["pageCount"]
        # None (stored as NULL) when page 1 has no allowed size.
        item["pageSize"] = rules.size_name(info["pages"][0])
    table.put_item(Item=item)


def already_processed(key, etag):
    response = table.get_item(Key={"fileKey": key, "etag": etag}, ConsistentRead=True)
    return "Item" in response


def move_file(bucket, key, etag, status):
    """Move uploads/<name> to processed/<name> or rejected/<name>.

    S3 has no "move" operation, so this is a copy followed by a delete. Both
    only go through if the file is still the version we checked: somebody may
    have uploaded a new one under the same name in the meantime.
    """
    target_key = f"{status}/{key.removeprefix(UPLOAD_PREFIX)}"
    s3.copy_object(
        Bucket=bucket,
        Key=target_key,
        CopySource={"Bucket": bucket, "Key": key},
        CopySourceIfMatch=etag,
    )
    s3.delete_object(Bucket=bucket, Key=key, IfMatch=etag)
    logger.info("Moved to s3://%s/%s", bucket, target_key)


def process_upload(record):
    """Check one uploaded PDF, described by one record of an S3 event."""
    bucket = record["s3"]["bucket"]["name"]
    # Keys in S3 events are URL-encoded: "my file.pdf" arrives as "my+file.pdf".
    key = unquote_plus(record["s3"]["object"]["key"])
    size = record["s3"]["object"].get("size")

    logger.info("Processing s3://%s/%s (%s bytes)", bucket, key, size)

    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
    except s3.exceptions.NoSuchKey:
        # SQS can deliver a message twice. If the first delivery already moved
        # the file, there is nothing left to do. Otherwise the file is really
        # missing, and that should be retried and end up in the DLQ.
        if already_processed(key, record["s3"]["object"]["eTag"]):
            logger.info("Already processed, skipping: %s", key)
            return
        raise

    # The ETag identifies the content we are about to read. Use the one from this
    # response, not from the event: the file may have been replaced since then.
    etag = obj["ETag"]

    info = read_pdf_info(obj["Body"].read())
    logger.info("PDF info: %s", json.dumps({"key": key, **info}))

    violations = rules.check({"key": key, **info})
    status = "rejected" if violations else "processed"
    logger.info("Result: %s", json.dumps({"key": key, "status": status, "violations": violations}))

    # Save first, move second. If the function stops in between, the file is
    # still in uploads/ and the retry simply does both steps again. The other way
    # round, a file could be moved without any record of why.
    # (The ETag is in quotes here but not in S3 events, so store it without them.)
    save_result(key, etag.strip('"'), info, status, violations)
    move_file(bucket, key, etag, status)


def process_message(message):
    """Unpack the S3 event that is stored as text in the SQS message body."""
    s3_event = json.loads(message["body"])

    # S3 sends this once, when the notification is configured, to test the queue.
    if s3_event.get("Event") == "s3:TestEvent":
        logger.info("Ignoring S3 test event")
        return

    # One S3 event can carry several records, so always loop.
    for record in s3_event["Records"]:
        process_upload(record)


def lambda_handler(event, context):
    failed = []
    for message in event["Records"]:
        try:
            process_message(message)
        except Exception:
            # Catch the error so the other messages in the batch still get processed.
            # logger.exception also writes the traceback to the log.
            attempt = message["attributes"]["ApproximateReceiveCount"]
            logger.exception("Message %s failed (attempt %s)", message["messageId"], attempt)
            failed.append({"itemIdentifier": message["messageId"]})

    # SQS deletes every message except the ones listed here. Those become visible
    # again after the visibility timeout, or move to the DLQ after 3 attempts.
    return {"batchItemFailures": failed}
