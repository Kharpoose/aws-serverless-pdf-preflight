# Architecture

This document explains why the pipeline is built the way it is. For the log output of each case, see [LOGS.md](./LOGS.md).

## Design goals

- **No event is lost silently.** A file that can't be processed must leave something behind that a person can find and retry.
- **The DLQ only holds real problems.** A PDF that breaks a rule is a result, not an error.
- **Processing a file twice does no harm.** Queues can repeat a message, so every step has to be repeatable.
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
3. If the function succeeds, the message is deleted. "Rejected" counts as success: the file was checked and the answer was no.
4. If it fails, the function returns the message ID in `batchItemFailures`. The message becomes visible again when the 180 seconds are over, and Lambda receives it again.
5. When a message has been received 3 times without success, SQS moves it to `PdfDeadLetterQueue`.

## What counts as an error

| Situation | Outcome |
|---|---|
| The PDF breaks a rule, is damaged or is encrypted | Saved as `rejected`, moved to `rejected/`, no retry |
| The file is gone, but a result for the same content exists | Repeated message; skipped |
| The file is gone and there is no result | Error: retried, then DLQ |
| The message can't be parsed, AWS returns an error, or there is a bug in the code | Error: retried, then DLQ |

Only errors raised by pypdf itself are treated as "unreadable PDF". Anything else, such as running out of memory, isn't the file's fault and must not get it rejected.

## Data model

`PdfResultsTable` has one item per file name and content:

| Attribute | Example | Notes |
|---|---|---|
| `fileKey` (partition key) | `uploads/brochure.pdf` | The path the file was uploaded to |
| `etag` (sort key) | `d41d8cd9...` | S3's fingerprint of the content |
| `status` | `processed` or `rejected` | Also the prefix the file was moved to |
| `violations` | list of rule, message, pages | Empty when accepted; at most 10 page numbers per rule |
| `pageCount`, `pageSize` | `2`, `A4` | Missing when the PDF couldn't be read; `pageSize` describes page 1 |
| `checkedAt` | `2026-12-22T05:01:57+00:00` | UTC |

The key decides what "the same" means. The same content under the same name is one item, however often it is processed. A corrected file under the same name gets its own item, and a query on `fileKey` returns the whole history.

A repeated write replaces the item instead of being refused with a condition. After a rule has changed, uploading a file again therefore updates its result.

## Moving a file safely

S3 has no move operation, so the function copies the file and then deletes the original. The order of the steps matters:

1. Read the file and remember its ETag.
2. Save the result.
3. Copy to `processed/` or `rejected/`, only if the ETag still matches (`CopySourceIfMatch`).
4. Delete from `uploads/`, only if the ETag still matches (`IfMatch`).

| What goes wrong | What happens |
|---|---|
| The function stops after step 2 or 3 | The file is still in `uploads/`. The retry repeats all steps with the same outcome |
| The function stops after step 4 | The retry finds no file but does find the result, and skips it |
| Someone uploads a new file under the same name in the middle | The ETag no longer matches, S3 refuses the copy or delete, and the retry checks the new file |

## Settings and why

| Setting | Value | Reason |
|---|---|---|
| Function `Timeout` | 30 s | The default of 3 s is too short for larger PDFs |
| Function `MemorySize` | 512 MB | Lambda assigns CPU in proportion to memory, and parsing PDFs is CPU work |
| Queue `VisibilityTimeout` | 180 s | AWS recommends at least 6 times the function timeout, so a message isn't delivered again while it is still being processed |
| Queue `maxReceiveCount` | 3 | Enough to get past a temporary problem without retrying a hopeless message forever |
| DLQ `MessageRetentionPeriod` | 14 days | The maximum, to leave time to investigate |
| Event source `BatchSize` | 5 | Fewer invocations when many files arrive, still well within the timeout for typical files |
| Event source `ReportBatchItemFailures` | on | Only the failed messages of a batch are retried |
| Table `BillingMode` | `PAY_PER_REQUEST` | No capacity to plan and no charge for reads and writes while idle |
| Log retention | 7 days | The default is to keep logs forever |

## Security

- **Function role:** permissions are written per prefix. The function may read and delete in `uploads/`, write to `processed/` and `rejected/`, and read or write single items in this one table. SAM also attaches the AWS managed policies for reading SQS queues and writing logs. Those are not limited to this project's queue and log group, and narrowing them down would be a next step.
- **Why `s3:ListBucket`:** without it S3 answers "access denied" instead of "not found" for a missing file, and the function couldn't recognize a repeated message.
- **Queue policy:** the S3 service may send messages to `PdfQueue`, but only on behalf of this bucket in this account (`aws:SourceArn` and `aws:SourceAccount` conditions).
- **Prefix filter:** only `.pdf` files under `uploads/` create an event. The function writes to other prefixes in the same bucket, and the filter keeps the pipeline from processing its own output.

## Avoiding a circular dependency

S3 checks that it can write to the queue at the moment the notification is configured, so the queue policy has to exist before the bucket (`DependsOn: PdfQueuePolicy`). The policy, however, contains the bucket's ARN. Referring to the bucket with `!GetAtt UploadBucket.Arn` would make each resource wait for the other, and CloudFormation refuses to deploy that.

The bucket therefore has a predictable name, `<stack-name>-<account-id>-<region>`, and the policy builds the ARN from the same parts instead of referring to the bucket.

## Known limitations

- Nobody is told about a rejected file; you have to look at the table or the `rejected/` prefix.
- `processed/` and `rejected/` hold one file per name. Uploading a different file under the same name replaces the earlier copy, while the table keeps both results.
- When a rejected file is corrected and uploaded again, the old version stays in `rejected/`.
- The upload filter is case-sensitive: `file.PDF` is not picked up.
- The function loads the whole file into memory, so very large PDFs would need more memory or a different approach.
