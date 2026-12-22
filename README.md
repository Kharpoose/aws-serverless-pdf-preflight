# Serverless PDF Preflight Pipeline

An event-driven pipeline on AWS that checks PDF files as soon as they are uploaded and sorts them into accepted and rejected. "Preflight" is the printing industry's word for checking a file before it goes to press: is it readable, are the pages a size we can print, and are they all the same?

Built as a learning/portfolio project to practice event-driven architecture, failure handling with queues, and infrastructure as code.

> **Status:** built and tested on AWS. The stack is not kept running, to avoid costs; everything can be recreated from the template with `sam deploy`. Ideas for extending it are under [Possible next steps](#possible-next-steps).

## Architecture

![Architecture diagram: a PDF uploaded to S3 goes through SQS to Lambda, which saves the result in DynamoDB and moves the file to processed/ or rejected/](docs/pdf-preflight-architecture.png)

<details>
<summary>The same flow as a Mermaid diagram</summary>

```mermaid
flowchart LR
    U["User"] -->|"upload PDF"| B["S3: uploads/"]
    B -->|"ObjectCreated event"| Q["SQS: PdfQueue"]
    Q -->|"up to 5 messages"| L["Lambda: PdfCheckerFunction"]
    L -->|"read file"| B
    L -->|"save result"| T["DynamoDB: PdfResultsTable"]
    L -->|"rules passed"| P["S3: processed/"]
    L -->|"rule broken"| R["S3: rejected/"]
    Q -->|"after 3 failed attempts"| D["SQS: PdfDeadLetterQueue"]
```

</details>

## How it works

1. A PDF is uploaded to the `uploads/` prefix of an S3 bucket.
2. S3 sends an event message to an SQS queue. Only `.pdf` files under `uploads/` are included.
3. The queue triggers a Lambda function, which downloads the file, reads it with [pypdf](https://pypi.org/project/pypdf/) and applies the [preflight rules](#preflight-rules).
4. The result is saved in a DynamoDB table: accepted or not, and which rules were broken on which pages.
5. The file is moved to `processed/` or `rejected/`, so `uploads/` only holds files that are still waiting.
6. If something unexpected goes wrong, only that message is retried. After 3 failed attempts SQS moves it to a dead-letter queue (DLQ), where it stays for 14 days so it can be inspected and sent again.

A bad PDF is not an error. It is a normal result, "rejected", and it is never retried.

## Preflight rules

| Rule | Rejected when |
|---|---|
| `UNREADABLE` | The file is damaged, or isn't a PDF at all |
| `ENCRYPTED` | The PDF has a password or usage restrictions |
| `NO_PAGES` | The PDF contains no pages |
| `PAGE_SIZE_NOT_ALLOWED` | A page isn't A3, A4, A5 or B5 (JIS, 182 x 257 mm) |
| `MIXED_PAGE_SIZES` | The pages don't all have the same size |

Sizes may be off by up to 1 mm, and portrait and landscape count as the same size. The size after trimming (TrimBox) is checked, so files with bleed and crop marks are fine. The rules live in [`rules.py`](src/pdf_checker/rules.py), which contains no AWS code.

## Example

**Input:** [`samples/mixed-sizes.pdf`](samples/mixed-sizes.pdf), one A4 page followed by one A5 page.

**Output:** the file is moved to `rejected/mixed-sizes.pdf`, and this item is saved in DynamoDB:

```json
{
  "fileKey": "uploads/mixed-sizes.pdf",
  "etag": "<hash of the content>",
  "status": "rejected",
  "violations": [
    {
      "rule": "MIXED_PAGE_SIZES",
      "message": "1 page(s) differ in size from page 1",
      "pages": [2]
    }
  ],
  "pageCount": 2,
  "pageSize": "A4",
  "checkedAt": "2026-12-22T05:01:57+00:00"
}
```

[docs/LOGS.md](docs/LOGS.md) walks through the log lines of an accepted file, a rejected file and a failed message.

## AWS services used

| Service | Role |
|---|---|
| S3 | Stores the PDFs, emits an event for each upload, and keeps accepted and rejected files apart |
| SQS | Buffers the events between S3 and Lambda; a second queue (DLQ) keeps the messages that keep failing |
| Lambda | Reads the PDF, applies the rules, saves the result and moves the file (Python 3.12) |
| DynamoDB | One result per file and content, on-demand billing |
| CloudWatch Logs | Function logs, kept for 7 days |
| IAM | Function permissions per prefix (`uploads/`, `processed/`, `rejected/`); a queue policy that lets only this bucket send messages |
| CloudFormation / SAM | Defines and deploys everything above from one template |

## Project structure

```
.
├── template.yaml                  # all infrastructure (AWS SAM)
├── src/
│   └── pdf_checker/
│       ├── app.py                 # Lambda handler: read, save, move
│       ├── rules.py               # preflight rules, no AWS code
│       └── requirements.txt       # pypdf
├── samples/
│   ├── valid-a4.pdf               # two A4 pages, accepted
│   ├── mixed-sizes.pdf            # A4 + A5, rejected
│   ├── letter-size.pdf            # US Letter, rejected
│   └── broken.pdf                 # a text file, rejected as unreadable
├── docs/
│   ├── pdf-preflight-architecture.png  # the diagram above
│   ├── ARCHITECTURE.md            # design decisions, data model and permissions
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

Use a lowercase stack name such as `pdf-preflight`: the bucket name is derived from it, and S3 doesn't allow uppercase letters. The bucket, queue and table names are printed under **Outputs** when the deployment finishes.

## Try it

Replace `<bucket-name>` and `<table-name>` with the `UploadBucketName` and `PdfResultsTableName` outputs.

```bash
# One accepted file and three rejected ones
aws s3 cp samples/ s3://<bucket-name>/uploads/ --recursive

# After a few seconds uploads/ is empty and the files are sorted
aws s3 ls s3://<bucket-name>/ --recursive

# The saved results, and the log
aws dynamodb scan --table-name <table-name>
sam logs --stack-name pdf-preflight --name PdfCheckerFunction --filter "Result"
```

**To see the dead-letter queue at work,** send a message the function can't understand: open `PdfQueue` in the SQS console, choose **Send and receive messages**, enter `hello` as the message body and choose **Send message**. It is tried about every 3 minutes and lands in the DLQ after roughly 10 minutes. Open the DLQ and choose **Poll for messages** to look at it, then delete it.

For a message that failed for a temporary reason, **Start DLQ redrive** on the DLQ page sends it back to the main queue instead.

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
- **A bad file is a result, not an error.** At first a broken PDF was retried 3 times and landed in the DLQ, although no retry can repair it. Now it is rejected right away, and a message in the DLQ means that something is really wrong.
- **The same message can arrive twice.** Retrying a message from the DLQ once processed a file two times. The result is now stored under the file name plus the content's ETag, so a repeat overwrites one item instead of adding a second.
- **Save first, move second.** If the function stops between the two steps, the file is still in `uploads/` and the retry finishes the job. In the opposite order, a file could be moved without a record of why.
- **Test with what is deployed.** pypdf needs an extra package to open AES-256 encrypted files. It was installed on the laptop but not in the Lambda package, so these files would have been rejected correctly in a local test and failed on AWS.
- **Watch for circular dependencies.** The bucket needs the queue policy and the policy needs the bucket's ARN. Building the ARN from a predictable bucket name breaks the loop. Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#avoiding-a-circular-dependency).
- **Cold starts are visible in the bill.** In one run the work took 94 ms but 965 ms was billed, because loading the runtime and libraries took 870 ms. A later invocation on the same, already warm instance was billed 72 ms.

## Possible next steps

- Email notification for rejected files and an alarm on the DLQ
- An API that returns a presigned upload URL
- Unit tests and CI
- Structured logs, and tighter IAM permissions for the queue and logs

## Documentation

| Doc | Covers |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design decisions, data model, settings, permissions |
| [LOGS.md](docs/LOGS.md) | How to view the logs and what each line means |

## License

[MIT](LICENSE)
