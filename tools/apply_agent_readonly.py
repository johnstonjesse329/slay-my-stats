"""Give the agent role (slay-my-stats-gamma-site-publisher) read-only access to the whole account.

    python tools/apply_agent_readonly.py            # owner profile: dry run
    python tools/apply_agent_readonly.py --apply    # owner profile: attach both policies
    python tools/apply_agent_readonly.py --check    # agent role (sms-claude): probe reads, exit 1 on any surprise

--check skips the Cost Explorer probe unless --cost-explorer is added: it costs $0.01 a request.

Two managed policies: AWS's own ReadOnlyAccess for the reads, and slay-my-stats-agent-readonly
(infra/iam/site-agent-readonly.json), which denies the secret values ReadOnlyAccess would
otherwise expose. The deny policy is attached first. Neither adds a write.

Two secrets are still readable elsewhere: Lambda environment variables hold fingerprints, but
other settings may hold secrets, so pass --query to get-function and list-functions; and the
origin secret sits in CloudFront's distribution config, so pass --query to list-distributions and
get-distribution. The gate function's code and the stack templates carry keys too, which is why
cloudfront:GetFunction and cloudformation:GetTemplate are denied.
"""
import argparse
import datetime
import json
import pathlib
import sys

import boto3
from botocore.exceptions import ClientError

ROLE = "slay-my-stats-gamma-site-publisher"
POLICY = "slay-my-stats-agent-readonly"
AWS_READONLY = "arn:aws:iam::aws:policy/ReadOnlyAccess"
DOC = pathlib.Path(__file__).resolve().parents[1] / "infra" / "iam" / "site-agent-readonly.json"


def apply(do_apply):
    iam = boto3.client("iam")
    account = boto3.client("sts").get_caller_identity()["Account"]
    arn = f"arn:aws:iam::{account}:policy/{POLICY}"
    doc = json.loads(DOC.read_text(encoding="utf-8").replace("ACCOUNT_ID", account))
    try:
        current = iam.get_policy(PolicyArn=arn)["Policy"]["DefaultVersionId"]
    except iam.exceptions.NoSuchEntityException:
        print(f"create {POLICY}")
        if do_apply:
            iam.create_policy(PolicyName=POLICY, PolicyDocument=json.dumps(doc),
                              Description="Keeps secret values out of the agent role's read-only access")
    else:
        live = iam.get_policy_version(PolicyArn=arn, VersionId=current)["PolicyVersion"]["Document"]
        if live == doc:
            print(f"{POLICY} is up to date")
        else:
            print(f"update {POLICY}")
            if do_apply:
                versions = iam.list_policy_versions(PolicyArn=arn)["Versions"]
                if len(versions) >= 5:
                    oldest = min((v for v in versions if not v["IsDefaultVersion"]), key=lambda v: v["CreateDate"])
                    iam.delete_policy_version(PolicyArn=arn, VersionId=oldest["VersionId"])
                iam.create_policy_version(PolicyArn=arn, PolicyDocument=json.dumps(doc), SetAsDefault=True)
    attached = {p["PolicyArn"] for p in iam.list_attached_role_policies(RoleName=ROLE)["AttachedPolicies"]}
    for policy in (arn, AWS_READONLY):  # the deny goes on first
        if policy not in attached:
            print(f"attach {policy.rsplit('/', 1)[1]}")
            if do_apply:
                iam.attach_role_policy(RoleName=ROLE, PolicyArn=policy)
    print("applied" if do_apply else "dry run only; add --apply")


def check(cost_explorer=False):
    session = boto3.Session(profile_name="sms-claude", region_name="us-west-2")
    c = session.client
    s3 = c("s3")
    today = datetime.date.today()
    function = c("lambda").list_functions(MaxItems=1)["Functions"][0]["FunctionName"]

    def read_first(bucket, prefix):
        key = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)["Contents"][0]["Key"]
        s3.get_object(Bucket=bucket, Key=key)["Body"].read()

    reads = {
        "lambda get-function": lambda: c("lambda").get_function(FunctionName=function),
        "lambda get-function-configuration": lambda: c("lambda").get_function_configuration(FunctionName=function),
        "cloudformation describe-stacks": lambda: c("cloudformation").describe_stacks(),
        "logs describe-log-groups": lambda: c("logs").describe_log_groups(limit=1),
        "cloudwatch describe-alarms": lambda: c("cloudwatch").describe_alarms(MaxRecords=1),
        "dynamodb list-tables": lambda: c("dynamodb").list_tables(),
        "events list-rules": lambda: c("events").list_rules(Limit=1),
        "sns list-topics": lambda: c("sns").list_topics(),
        "cloudfront list-distributions": lambda: c("cloudfront").list_distributions(),
        "iam list-attached-role-policies": lambda: c("iam").list_attached_role_policies(RoleName=ROLE),
        "s3 get-bucket-lifecycle": lambda: s3.get_bucket_lifecycle_configuration(Bucket="slay-my-stats-data"),
        "gamma data-bucket log": lambda: read_first("slay-my-stats-gamma-access-logs", "s3-data/"),
        "gamma site log": lambda: read_first("slay-my-stats-gamma-access-logs", "site/"),
        "prod data-bucket log": lambda: read_first("slay-my-stats-access-logs", "s3-data/"),
        "prod site log": lambda: read_first("slay-my-stats-access-logs", "site/"),
    }
    if cost_explorer:
        reads["cost explorer"] = lambda: c("ce", region_name="us-east-1").get_cost_and_usage(
            TimePeriod={"Start": str(today - datetime.timedelta(days=2)), "End": str(today)},
            Granularity="DAILY", Metrics=["UnblendedCost"])
    else:
        print("skip  cost explorer: not probed without --cost-explorer")
    secrets = {
        f"ssm {name}": (lambda n=name: c("ssm").get_parameter(Name=n, WithDecryption=False))
        for name in ("/slay-my-stats/session-key", "/slay-my-stats/steam-api-key")
    }
    secrets["cloudformation get-template"] = lambda: [
        c("cloudformation").get_template(StackName=name) for name in ("SlayMyStatsStack", "SlayMyStatsGammaStack")]
    secrets["cloudfront get-function"] = lambda: c("cloudfront").get_function(
        Name=c("cloudfront").list_functions()["FunctionList"]["Items"][0]["Name"])
    secrets["ssm by path"] = lambda: c("ssm").get_parameters_by_path(Path="/", Recursive=True, MaxResults=1)
    failed = 0
    for group, want_denied in ((reads, False), (secrets, True)):
        for name, call in group.items():
            try:
                call()
                result = "allowed"
            except ClientError as e:
                result = e.response["Error"]["Code"]
            good = result.startswith("AccessDenied") if want_denied else result == "allowed"
            failed += not good
            print(f"{'ok  ' if good else 'FAIL'}  {name}: {result}")
    if failed:
        sys.exit(f"{failed} check(s) failed")


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False, description="Give the agent role read-only access to the account.")
    ap.add_argument("--apply", action="store_true", help="attach both policies (default: dry run)")
    ap.add_argument("--check", action="store_true", help="probe the agent role's reads")
    ap.add_argument("--cost-explorer", action="store_true",
                    help="with --check, also probe Cost Explorer; it costs $0.01 a request")
    args = ap.parse_args(argv)
    check(args.cost_explorer) if args.check else apply(args.apply)


if __name__ == "__main__":
    main()
