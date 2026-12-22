"""PDF checker Lambda.

Step 2: S3 puts a message on an SQS queue when a PDF lands under uploads/,
and the queue triggers this function. It reads the PDF and logs its page count
and page sizes. Messages that fail 3 times are moved to a dead-letter queue.
Later steps add preflight rules, DynamoDB and notifications.
"""
import io
import json
import logging
from urllib.parse import unquote_plus

import boto3
from pypdf import PdfReader

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Created once per execution environment (on a cold start) and reused by
# every warm invocation that follows, instead of being rebuilt on each call.
s3 = boto3.client("s3")

# PDF page sizes are stored in points: 1 point = 1/72 inch = 25.4/72 mm.
MM_PER_POINT = 25.4 / 72


def points_to_mm(value):
    return round(float(value) * MM_PER_POINT, 1)


def read_pdf_info(pdf_bytes):
    """Return the page count and the size of every page in millimetres."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    if reader.is_encrypted:
        return {"encrypted": True}

    pages = []
    for number, page in enumerate(reader.pages, start=1):
        box = page.mediabox
        pages.append({
            "page": number,
            "widthMm": points_to_mm(box.width),
            "heightMm": points_to_mm(box.height),
            "rotation": page.rotation,  # 0, 90, 180 or 270 degrees
        })
    return {"encrypted": False, "pageCount": len(pages), "pages": pages}


def process_upload(record):
    """Read one uploaded PDF, described by one record of an S3 event."""
    bucket = record["s3"]["bucket"]["name"]
    # Keys in S3 events are URL-encoded: "my file.pdf" arrives as "my+file.pdf".
    key = unquote_plus(record["s3"]["object"]["key"])
    size = record["s3"]["object"].get("size")

    logger.info("Processing s3://%s/%s (%s bytes)", bucket, key, size)

    obj = s3.get_object(Bucket=bucket, Key=key)
    info = read_pdf_info(obj["Body"].read())

    logger.info("PDF info: %s", json.dumps({"key": key, **info}))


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
