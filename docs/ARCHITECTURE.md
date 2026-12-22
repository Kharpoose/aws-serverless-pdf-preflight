# Architecture

This document explains why the pipeline is built the way it is. For the log output of each case, see [LOGS.md](./LOGS.md).

## Design goals

- **No event is lost silently.** A file that can't be processed must leave something behind that a person can find and retry.
- **One bad file doesn't affect the others.** Failures are handled per message, not per batch.
- **Everything is in the template.** The whole stack can be created and removed with one command.

## Why there is a queue between S3 and Lambda

S3 can invoke Lambda directly, and the first version of this project did exactly that. The difference shows up when a file fails:

| | S3 invokes Lambda directly | S3 sends to SQS, SQS triggers Lambda |
|---|---|---|
| Attempts | 3 (Lambda's default for asynchronous calls) | 3 (`maxReceiveCount`, configurable) |
| Wait between attempts | About 1 minute, then about 2 | 3 minutes (`VisibilityTimeout`) |
| After the last attempt | The event is discarded | The message is moved to the DLQ and kept for 14 days |
| Retrying later | Upload the file again | Redrive the message from the DLQ |
| Sudden burst of uploads | Each event starts its own invocation | Messages wait in the queue and are processed in batches |

Lambda can also send failed asynchronous events to a DLQ or a failure destination without a separate queue in front. SQS was chosen here because it adds buffering, batching and control over the retry timing as well.

## Life of a message

1. S3 writes the event to `PdfQueue`.
2. Lambda receives the message. SQS doesn't delete it yet; it hides it from other readers for 180 seconds.
3. If the function succeeds, the message is deleted.
4. If it fails, the function returns the message ID in `batchItemFailures`. The message becomes visible again when the 180 seconds are over, and Lambda receives it again.
5. When a message has been received 3 times without success, SQS moves it to `PdfDeadLetterQueue`.

## Settings and why

| Setting | Value | Reason |
|---|---|---|
| Function `Timeout` | 30 s | The default of 3 s is too short for larger PDFs |
| Function `MemorySize` | 512 MB | Lambda assigns CPU in proportion to memory, and parsing PDFs is CPU work |
| Queue `VisibilityTimeout` | 180 s | AWS recommends at least 6 times the function timeout, so a message isn't delivered again while it is still being processed |
| Queue `maxReceiveCount` | 3 | Enough to get past a temporary problem without retrying a broken file forever |
| DLQ `MessageRetentionPeriod` | 14 days | The maximum, to leave time to investigate |
| Event source `BatchSize` | 5 | Fewer invocations when many files arrive, still well within the timeout for typical files |
| Event source `ReportBatchItemFailures` | on | Only the failed messages of a batch are retried |
| Log retention | 7 days | The default is to keep logs forever |

## Security

- **Function role:** read-only access to this one bucket; it can't write to it. SAM also attaches the AWS managed policies for reading SQS queues and writing logs. Those are not limited to this project's queue and log group, and narrowing them down is on the roadmap.
- **Queue policy:** the S3 service may send messages to `PdfQueue`, but only on behalf of this bucket in this account (`aws:SourceArn` and `aws:SourceAccount` conditions).
- **Prefix filter:** only `.pdf` files under `uploads/` create an event. Later stages will write to other prefixes in the same bucket, and the filter keeps the pipeline from processing its own output.

## Avoiding a circular dependency

S3 checks that it can write to the queue at the moment the notification is configured, so the queue policy has to exist before the bucket (`DependsOn: PdfQueuePolicy`). The policy, however, contains the bucket's ARN. Referring to the bucket with `!GetAtt UploadBucket.Arn` would make each resource wait for the other, and CloudFormation refuses to deploy that.

The bucket therefore has a predictable name, `<stack-name>-<account-id>-<region>`, and the policy builds the ARN from the same parts instead of referring to the bucket.

## Known limitations

- Results are only written to the logs for now; there is no stored record per file.
- A broken file is retried even though a retry can't fix it. The planned preflight rules will treat an unreadable PDF as a result ("rejected"), so that the DLQ only receives unexpected errors.
- SQS standard queues can occasionally deliver a message twice. That is harmless while the function only writes logs, and has to be handled once results are stored.
- The function loads the whole file into memory, so very large PDFs would need more memory or a different approach.
