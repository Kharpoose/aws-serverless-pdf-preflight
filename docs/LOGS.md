# Reading the logs

Everything the function does is written to CloudWatch Logs. This page explains the lines you will see for an accepted file, for rejected files, for a message that fails, and right after a deployment.

The examples are shortened: timestamps and the log stream name are removed, and `<bucket-name>`, `<request-id>` and `<message-id>` stand for real values.

## Viewing the logs

From the terminal:

```bash
# Last 10 minutes (the default)
sam logs --stack-name pdf-preflight --name PdfCheckerFunction

# Only the results, from the last hour
sam logs --stack-name pdf-preflight --name PdfCheckerFunction --start-time "1 hour ago" --filter "Result"

# Only failed messages
sam logs --stack-name pdf-preflight --name PdfCheckerFunction --start-time "1 hour ago" --filter "failed"
```

In the console: **CloudWatch > Log groups > /aws/lambda/pdf-preflight-PdfCheckerFunction-...**

Timestamps are in UTC.

## Lines that Lambda writes on its own

| Line | Meaning |
|---|---|
| `INIT_START Runtime Version: python:3.12...` | A new execution environment is starting (a cold start) |
| `Found credentials in environment variables.` | Written by boto3; it picked up the function's IAM role |
| `START RequestId: <request-id>` | One invocation begins |
| `END RequestId: <request-id>` | The invocation is over |
| `REPORT RequestId: <request-id> ...` | Summary of the invocation, see below |

### The REPORT line

```
REPORT RequestId: <request-id>  Duration: 93.82 ms  Billed Duration: 965 ms  Memory Size: 512 MB  Max Memory Used: 115 MB  Init Duration: 870.22 ms
```

| Field | Meaning |
|---|---|
| `Duration` | Time spent in the handler |
| `Init Duration` | Time spent starting the environment and importing libraries; only present on a cold start |
| `Billed Duration` | What is charged: duration plus init duration, rounded up |
| `Memory Size` / `Max Memory Used` | Configured memory and the peak actually used |

## An accepted file

Upload [`samples/valid-a4.pdf`](../samples/valid-a4.pdf):

```
[INFO] Processing s3://<bucket-name>/uploads/valid-a4.pdf (890 bytes)
[INFO] PDF info: {"key": "uploads/valid-a4.pdf", "readable": true, "encrypted": false, "pageCount": 2, "pages": [{"page": 1, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0}, {"page": 2, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0}]}
[INFO] Result: {"key": "uploads/valid-a4.pdf", "status": "processed", "violations": []}
[INFO] Moved to s3://<bucket-name>/processed/valid-a4.pdf
```

- `Processing` is written before the file is downloaded, so it appears for every attempt, successful or not.
- `PDF info` is what was measured. 210 x 297 mm is A4.
- `Result` is the decision. An empty `violations` list means that every rule passed.
- `Moved to` is the last step. If this line is there, the result is saved, the file is in its final place and the message is deleted from the queue.

## A rejected file

Upload [`samples/mixed-sizes.pdf`](../samples/mixed-sizes.pdf), an A4 page followed by an A5 page:

```
[INFO] Processing s3://<bucket-name>/uploads/mixed-sizes.pdf (528 bytes)
[INFO] PDF info: {"key": "uploads/mixed-sizes.pdf", "readable": true, "encrypted": false, "pageCount": 2, "pages": [{"page": 1, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0}, {"page": 2, "widthMm": 148.0, "heightMm": 210.0, "rotation": 0}]}
[INFO] Result: {"key": "uploads/mixed-sizes.pdf", "status": "rejected", "violations": [{"rule": "MIXED_PAGE_SIZES", "message": "1 page(s) differ in size from page 1", "pages": [2]}]}
[INFO] Moved to s3://<bucket-name>/rejected/mixed-sizes.pdf
```

There is no `[ERROR]` line and no retry: the function did its job, and the answer was no.

### A file that isn't a PDF

Upload [`samples/broken.pdf`](../samples/broken.pdf), a text file with a `.pdf` extension:

```
[INFO] Processing s3://<bucket-name>/uploads/broken.pdf (43 bytes)
[WARNING] invalid pdf header: b'This '
[WARNING] EOF marker not found
[WARNING] Unreadable PDF: PdfStreamError: Stream has ended unexpectedly
[INFO] PDF info: {"key": "uploads/broken.pdf", "readable": false}
[INFO] Result: {"key": "uploads/broken.pdf", "status": "rejected", "violations": [{"rule": "UNREADABLE", "message": "The file is damaged or is not a PDF"}]}
[INFO] Moved to s3://<bucket-name>/rejected/broken.pdf
```

| Line | Written by | Meaning |
|---|---|---|
| `invalid pdf header: b'This '` | pypdf | A PDF starts with `%PDF-`. This file starts with "This ", the first word of the text |
| `EOF marker not found` | pypdf | A PDF ends with an `%%EOF` marker, and this file has none |
| `Unreadable PDF: PdfStreamError: ...` | the function | pypdf gave up. The function turns that into the result `UNREADABLE` |

## A message that fails

Files no longer cause this, so send a message by hand: open `PdfQueue` in the SQS console, choose **Send and receive messages**, enter `hello` as the body and choose **Send message**.

```
[ERROR] Message <message-id> failed (attempt 1)
Traceback (most recent call last):
  ...
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)
```

The function expects an S3 event in JSON format and `hello` isn't JSON. The error is caught and the message is reported to SQS as failed. The attempt number is how many times SQS has delivered it.

| When | What you see |
|---|---|
| Right after sending | `failed (attempt 1)` |
| About 3 minutes later | `failed (attempt 2)` |
| About 6 minutes later | `failed (attempt 3)` |
| About 9 minutes later | No new log line. SQS moves the message to the dead-letter queue without calling the function again |

The 3 minutes come from the queue's visibility timeout (180 seconds).

To look at the message, open the queue whose name starts with `pdf-preflight-PdfDeadLetterQueue` and choose **Send and receive messages > Poll for messages**.

## A repeated message

```
[INFO] Already processed, skipping: uploads/valid-a4.pdf
```

SQS occasionally delivers a message twice, and a redrive from the DLQ can repeat one as well. The first delivery already moved the file, and the table has a result for it, so there is nothing left to do.

## After a deployment

```
[INFO] Ignoring S3 test event
```

When a bucket notification is created, S3 sends one `s3:TestEvent` message to check that it can write to the queue. It doesn't describe a file, so the function skips it.

## Good to know

- **The Errors metric stays at 0.** The function catches the error and returns the failed message IDs, so from Lambda's point of view the invocation succeeded. Watch the number of messages in the DLQ instead.
- **A rejected file is not a failed message.** Look for `"status": "rejected"` to find bad PDFs, and for `failed` to find technical problems.
- **Same message ID, different request IDs.** Each retry is a new invocation with a new `RequestId`. Use the message ID to follow one file through its attempts.
- **Logs are kept for 7 days**, as set in `template.yaml`.
