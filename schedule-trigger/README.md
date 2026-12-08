# schedule-trigger

Dispatches the `baystateconference` repo's `fetch-schedule.yaml` GitHub Actions workflow once a day, at a fixed 05:00 UTC (midnight EST / 1am EDT - the exact local hour doesn't matter here, so one rule covers it year-round without tracking the DST boundary), via a classic AWS EventBridge rule calling the GitHub REST API directly as an [API Destination](https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-api-destinations.html) - no Lambda involved, since it's a single authenticated HTTP POST.

This exists because GitHub Actions' own `schedule:` cron trigger is best-effort and can drift by a couple of hours under load; EventBridge fires at the configured time precisely.
See `template.yaml` for the full resource set: a `Connection` (holds the GitHub auth header and the headers sent with every request), an `ApiDestination` (the dispatch endpoint), an IAM role (EventBridge needs this to invoke the destination, even though the connection holds the actual credentials), and the `Rule` itself.

Note this is EventBridge **Rules**, not EventBridge **Scheduler** - Scheduler has no API destination target type (only rules/pipes do), which is why this isn't built on `AWS::Scheduler::Schedule` despite that being the newer/more commonly recommended service for cron-style schedules.

## One-time bootstrap

1. Create a new fine-grained GitHub PAT at [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new), scoped to **only** the `baystateconference` repo, with the **Actions** permission set to **Read and write** and nothing else.
   This is deliberately a separate PAT from `rss-news`'s (which is scoped to Contents only) - least privilege per use case.
2. Store it in Secrets Manager as a pre-formatted `Authorization` header value (so `template.yaml` never needs to concatenate a prefix onto a dynamic reference). This has to be Secrets Manager, not SSM - CloudFormation's `{{resolve:ssm-secure:...}}` dynamic reference isn't supported on `AWS::Events::Connection`'s `ApiKeyValue` property, but `{{resolve:secretsmanager:...}}` is. Run this yourself rather than pasting the token into chat:
   ```sh
   aws secretsmanager create-secret \
     --region us-east-2 \
     --name schedule-trigger/github-auth-header \
     --secret-string "Bearer <paste the new PAT here>"
   ```

## Deploying

```sh
./deploy.sh
```

Plain CloudFormation, not SAM - there's no Lambda code to build here, just infrastructure.

## Verifying

Schedule-based EventBridge rules can't be invoked on demand through the API - the only way to force an off-schedule test is to temporarily point the rule at a short `rate(...)` expression, confirm it fires, then change it back (or just wait for the next real 05:00 UTC firing):

```sh
aws events put-rule --region us-east-2 --name daily-fetch-schedule-trigger \
  --schedule-expression "rate(2 minutes)" --state ENABLED
# wait a couple minutes, check the Actions tab below, then:
./deploy.sh   # restores the real cron(0 5 * * ? *) schedule from template.yaml
```

Either way, check that a new `Fetch Schedule Data` run starts in the [repo's Actions tab](https://github.com/ZibingZhang/baystateconference/actions/workflows/fetch-schedule.yaml) within a few seconds of the rule firing.
A successful run should cascade into a `Deploy Jekyll site to Pages` run via `jekyll.yaml`'s existing `workflow_run` trigger, same as it does today.

## AWS console links

Everything's deployed to `us-east-2`.

- [EventBridge rules](https://us-east-2.console.aws.amazon.com/events/home?region=us-east-2#/eventbus/default/rules) - the `daily-fetch-schedule-trigger` rule, on the default event bus.
- [EventBridge API destinations](https://us-east-2.console.aws.amazon.com/events/home?region=us-east-2#/apidestinations) - `github-fetch-schedule-dispatch`, and the `github-dispatch-connection` connection it uses.
- [Secrets Manager](https://us-east-2.console.aws.amazon.com/secretsmanager/listsecrets?region=us-east-2) - where the GitHub auth header lives, as `schedule-trigger/github-auth-header`.
- [CloudFormation](https://us-east-2.console.aws.amazon.com/cloudformation/home?region=us-east-2#/stacks) - the `bsc-schedule-trigger` stack this template manages.
