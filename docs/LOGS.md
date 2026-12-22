# Reading the logs

Everything the function does is written to CloudWatch Logs. This page explains the lines you will see for a valid file, for a broken file, and right after a deployment.

The examples are shortened: timestamps and the log stream name are removed, and `<bucket-name>`, `<request-id>` and `<message-id>` stand for real values.

## Viewing the logs

From the terminal:

```bash
# Last 10 minutes (the default)
sam logs --stack-name pdf-preflight --name PdfCheckerFunction

# Only the results, from the last hour
sam logs --stack-name pdf-preflight --name PdfCheckerFunction --start-time "1 hour ago" --filter "PDF info"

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

## A valid file

Upload [`samples/valid-a4.pdf`](../samples/valid-a4.pdf):

```
[INFO] Processing s3://<bucket-name>/uploads/valid-a4.pdf (890 bytes)
[INFO] PDF info: {"key": "uploads/valid-a4.pdf", "encrypted": false, "pageCount": 2, "pages": [{"page": 1, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0}, {"page": 2, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0}]}
```

- `Processing` is written before the file is downloaded, so it appears for every attempt, successful or not.
- `PDF info` is the result. 210 x 297 mm is A4. If this line is there, the file was processed and its message was deleted from the queue.

## A broken file

Upload [`samples/broken.pdf`](../samples/broken.pdf), a text file with a `.pdf` extension:

```
[INFO] Processing s3://<bucket-name>/uploads/broken.pdf (43 bytes)
[WARNING] invalid pdf header: b'This '
[WARNING] EOF marker not found
[ERROR] Message <message-id> failed (attempt 1)
Traceback (most recent call last):
  ...
pypdf.errors.PdfStreamError: Stream has ended unexpectedly
```

| Line | Written by | Meaning |
|---|---|---|
| `invalid pdf header: b'This '` | pypdf | A PDF starts with `%PDF-`. This file starts with "This ", the first word of the text |
| `EOF marker not found` | pypdf | A PDF ends with an `%%EOF` marker, and this file has none |
| `Message ... failed (attempt 1)` | the function | The error was caught and the message is reported to SQS as failed. The number is how many times SQS has delivered it |
| `PdfStreamError: Stream has ended unexpectedly` | pypdf | The final error: the file ended before pypdf found the structure it needs |

### What happens next

| When | What you see |
|---|---|
| Right after the upload | `failed (attempt 1)` |
| About 3 minutes later | `failed (attempt 2)` |
| About 6 minutes later | `failed (attempt 3)` |
| About 9 minutes later | No new log line. SQS moves the message to the dead-letter queue without calling the function again |

The 3 minutes come from the queue's visibility timeout (180 seconds). The PDF itself stays in `uploads/`; only the message moves.

To look at the message, open the queue whose name starts with `pdf-preflight-PdfDeadLetterQueue` in the SQS console and choose **Send and receive messages > Poll for messages**. The body is the original S3 event, including the bucket name and the file key.

## After a deployment

```
[INFO] Ignoring S3 test event
```

When a bucket notification is created, S3 sends one `s3:TestEvent` message to check that it can write to the queue. It doesn't describe a file, so the function skips it.

## Good to know

- **The Errors metric stays at 0.** The function catches the error and returns the failed message IDs, so from Lambda's point of view the invocation succeeded. Watch the number of messages in the DLQ instead.
- **Same message ID, different request IDs.** Each retry is a new invocation with a new `RequestId`. Use the message ID to follow one file through its attempts.
- **Logs are kept for 7 days**, as set in `template.yaml`.
