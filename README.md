# Serverless PDF Preflight Pipeline

An event-driven pipeline on AWS that inspects PDF files as soon as they are uploaded. "Preflight" is the printing industry's word for checking a file before it goes to press: is it readable, how many pages does it have, and what size are they?

Built as a learning/portfolio project to practice event-driven architecture, failure handling with queues, and infrastructure as code.

> **Status: work in progress.** The upload, queue and inspection stages work today. Rules, stored results and notifications are next; see the [Roadmap](#roadmap).

## Architecture

```mermaid
flowchart LR
    U["User"] -->|"upload PDF"| B["S3: uploads/"]
    B -->|"ObjectCreated event"| Q["SQS: PdfQueue"]
    Q -->|"up to 5 messages"| L["Lambda: PdfCheckerFunction"]
    L -->|"read file"| B
    L -->|"page count and sizes"| C["CloudWatch Logs"]
    Q -->|"after 3 failed attempts"| D["SQS: PdfDeadLetterQueue"]
```

## How it works

1. A PDF is uploaded to the `uploads/` prefix of an S3 bucket.
2. S3 sends an event message to an SQS queue. Only `.pdf` files under `uploads/` are included.
3. The queue triggers a Lambda function, which downloads the file and reads it with [pypdf](https://pypi.org/project/pypdf/).
4. The function logs the page count, the size of every page in millimetres, and the page rotation.
5. If a file can't be read, only that message is retried. After 3 failed attempts SQS moves it to a dead-letter queue (DLQ), where it stays for 14 days so it can be inspected and sent again.

## Example

**Input:** [`samples/valid-a4.pdf`](samples/valid-a4.pdf), a two-page A4 document.

**Output** (CloudWatch Logs, formatted for readability):

```json
{
  "key": "uploads/valid-a4.pdf",
  "encrypted": false,
  "pageCount": 2,
  "pages": [
    { "page": 1, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0 },
    { "page": 2, "widthMm": 210.0, "heightMm": 297.0, "rotation": 0 }
  ]
}
```

**What about a broken file?** [`samples/broken.pdf`](samples/broken.pdf) is a text file with a `.pdf` extension. The function fails to parse it, retries, and the message ends up in the DLQ. [docs/LOGS.md](docs/LOGS.md) walks through every log line this produces.

## AWS services used

| Service | Role |
|---|---|
| S3 | Stores the uploaded PDFs and emits an event for each one |
| SQS | Buffers the events between S3 and Lambda; a second queue (DLQ) keeps the messages that keep failing |
| Lambda | Reads the PDF and extracts page information (Python 3.12) |
| CloudWatch Logs | Function logs, kept for 7 days |
| IAM | Read-only bucket access for the function; a queue policy that lets only this bucket send messages |
| CloudFormation / SAM | Defines and deploys everything above from one template |

## Project structure

```
.
├── template.yaml                  # all infrastructure (AWS SAM)
├── src/
│   └── pdf_checker/
│       ├── app.py                 # Lambda handler
│       └── requirements.txt       # pypdf
├── samples/
│   ├── valid-a4.pdf               # two A4 pages, processed successfully
│   └── broken.pdf                 # not a real PDF, ends up in the DLQ
├── docs/
│   ├── ARCHITECTURE.md            # design decisions, settings and permissions
│   └── LOGS.md                    # how to read the logs, line by line
├── .gitignore
├── LICENSE
└── README.md
```

## Deploy

**Prerequisites:** an AWS account, [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html), and Python 3.12 (`sam build` needs the same version as the Lambda runtime).

```bash
sam build
sam deploy --guided
```

Use a lowercase stack name such as `pdf-preflight`: the bucket name is derived from it, and S3 doesn't allow uppercase letters. The bucket and queue names are printed under **Outputs** when the deployment finishes.

## Try it

Replace `<bucket-name>` with the `UploadBucketName` output.

```bash
# A valid file: look for the "PDF info" line
aws s3 cp samples/valid-a4.pdf s3://<bucket-name>/uploads/valid-a4.pdf
sam logs --stack-name pdf-preflight --name PdfCheckerFunction

# A broken file: retried about every 3 minutes, in the DLQ after roughly 10 minutes
aws s3 cp samples/broken.pdf s3://<bucket-name>/uploads/broken.pdf
```

To see the failed message, open the DLQ in the SQS console and choose **Send and receive messages > Poll for messages**.

To retry it, fix the cause first: upload a valid PDF under the same name (`uploads/broken.pdf`). Then choose **Start DLQ redrive** on the DLQ page. The message goes back to the main queue and is processed successfully this time.

## Cost and cleanup

At learning-project scale the cost is close to zero. One thing to know: Lambda keeps polling the queue even when it is empty, and those polls count as SQS requests, so don't leave the stack running if you no longer need it.

The bucket has to be empty before the stack can be deleted:

```bash
aws s3 rm s3://<bucket-name> --recursive
sam delete
```

## Lessons learned

- **Asynchronous invocations fail silently.** In the first version S3 triggered Lambda directly. A broken file was attempted 3 times within 3 minutes, and then the event was gone; the only trace was a log entry. Putting SQS and a DLQ in between keeps the failed event.
- **Report failures per message.** Without `ReportBatchItemFailures`, one bad file would send its whole batch back to the queue, including files that were already processed.
- **Catching an error hides it from the metrics.** The function reports failed messages instead of raising, so Lambda's `Errors` metric stays at 0. The DLQ is the thing to monitor.
- **Watch for circular dependencies.** The bucket needs the queue policy and the policy needs the bucket's ARN. Building the ARN from a predictable bucket name breaks the loop. Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#avoiding-a-circular-dependency).
- **Cold starts are visible in the bill.** In one run the work took 94 ms but 965 ms was billed, because loading the runtime and libraries took 870 ms. A later invocation on the same, already warm instance was billed 72 ms.

## Roadmap

- [x] S3 upload triggers a Lambda function that reads the PDF
- [x] SQS queue and dead-letter queue between S3 and Lambda
- [ ] Preflight rules (allowed page sizes, consistent sizes, page count), results in DynamoDB, files moved to `processed/` or `rejected/`
- [ ] Email notification for rejected files and an alarm on the DLQ
- [ ] API that returns a presigned upload URL
- [ ] Unit tests, CI, structured logs and tighter IAM permissions

## Documentation

| Doc | Covers |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design decisions, queue settings, permissions |
| [LOGS.md](docs/LOGS.md) | How to view the logs and what each line means |

## License

[MIT](LICENSE)
