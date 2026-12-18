"""Give the agent role (slay-my-stats-gamma-site-publisher) read-only access across the project.

    python tools/apply_agent_readonly.py            # owner profile: dry run
    python tools/apply_agent_readonly.py --apply    # owner profile: create/update + attach the managed policy
    python tools/apply_agent_readonly.py --check    # agent role (sms-claude): probe the reads, fail loudly on any denied

The policy is infra/iam/site-agent-readonly.json (reads only; the role's existing explicit Denies
on raw uploads and the like still win, and secret values stay excluded). Run --check after a
change and whenever a session reports an AccessDenied on a read.
"""
import json
import os
import pathlib
import subprocess
import sys

ROLE = "slay-my-stats-gamma-site-publisher"
POLICY = "slay-my-stats-agent-readonly"
DOC = pathlib.Path(__file__).resolve().parents[1] / "infra" / "iam" / "site-agent-readonly.json"


def apply(do_apply):
    import boto3
    iam = boto3.client("iam")
    account = boto3.client("sts").get_caller_identity()["Account"]
    arn = f"arn:aws:iam::{account}:policy/{POLICY}"
    doc = json.dumps(json.loads(DOC.read_text(encoding="utf-8").replace("ACCOUNT_ID", account)), separators=(",", ":"))
    print(f"managed policy {POLICY}: {len(doc)} of 6144 characters")
    attached = {p["PolicyName"] for p in iam.list_attached_role_policies(RoleName=ROLE)["AttachedPolicies"]}
    print(f"role has {len(attached)} managed policies: {sorted(attached)}")
    try:
        versions = iam.list_policy_versions(PolicyArn=arn)["Versions"]
    except iam.exceptions.NoSuchEntityException:
        versions = None
    print("  create it" if versions is None else "  add a new default version")
    if do_apply:
        if versions is None:
            iam.create_policy(PolicyName=POLICY, PolicyDocument=doc, Description="Read-only access for the agent role")
        else:
            if len(versions) >= 5:
                old = sorted((v for v in versions if not v["IsDefaultVersion"]), key=lambda v: v["CreateDate"])
                iam.delete_policy_version(PolicyArn=arn, VersionId=old[0]["VersionId"])
            iam.create_policy_version(PolicyArn=arn, PolicyDocument=doc, SetAsDefault=True)
    if POLICY not in attached:
        print("  attach it to the role")
        if do_apply:
            iam.attach_role_policy(RoleName=ROLE, PolicyArn=arn)
    print("applied" if do_apply else "dry run only; add --apply")


def check():
    env = {**os.environ, "AWS_PROFILE": "sms-claude", "AWS_PAGER": ""}
    s3 = "s3api list-objects-v2 --max-items 1 --bucket"
    probes = [
        "lambda list-functions --max-items 1",
        "cloudformation describe-stacks",
        "logs describe-log-groups --max-items 1",
        "cloudwatch describe-alarms --max-items 1",
        "ce get-cost-and-usage --time-period Start=2026-12-01,End=2026-12-02 --granularity DAILY --metrics UnblendedCost",
        "dynamodb list-tables", "events list-rules", "sns list-topics",
        "cloudfront list-distributions --max-items 1", "iam get-role --role-name " + ROLE,
        "s3api get-bucket-policy --bucket slay-my-stats-data", "s3api get-bucket-logging --bucket slay-my-stats-gamma-data",
        f"{s3} slay-my-stats-gamma-access-logs --prefix s3-data/", f"{s3} slay-my-stats-access-logs --prefix s3-data/",
    ]
    bad = []
    for p in probes:
        r = subprocess.run(["aws", *p.split()], env=env, capture_output=True, text=True)
        print(("ok      " if r.returncode == 0 else "DENIED  ") + p)
        if r.returncode:
            bad.append(p)
    # object-level reads need a real key
    for bucket, prefix in (("slay-my-stats-gamma-access-logs", "s3-data/"), ("slay-my-stats-access-logs", "s3-data/"),
                           ("slay-my-stats-gamma-access-logs", "site/")):
        ls = subprocess.run(["aws", "s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix + ("gamma-data/" if "s3-data" in prefix else ""),
                             "--max-items", "1", "--query", "Contents[0].Key", "--output", "text"], env=env, capture_output=True, text=True)
        line = ls.stdout.split()[:1]
        if line:
            key = line[0]
            r = subprocess.run(["aws", "s3", "cp", f"s3://{bucket}/{key}", "-"], env=env, capture_output=True)
            print(("ok      " if r.returncode == 0 else "DENIED  ") + f"get {bucket}/{prefix}*")
            if r.returncode:
                bad.append(f"get {bucket}/{prefix}*")
    fn = subprocess.run(["aws", "lambda", "list-functions", "--max-items", "1", "--query", "Functions[0].FunctionName", "--output", "text"],
                        env=env, capture_output=True, text=True).stdout.strip()
    r = subprocess.run(["aws", "lambda", "get-function", "--function-name", fn, "--query", "Configuration.LastModified", "--output", "text"],
                       env=env, capture_output=True, text=True)
    print(("ok      " if r.returncode == 0 else "DENIED  ") + "lambda get-function")
    if r.returncode:
        bad.append("lambda get-function")
    if bad:
        sys.exit(f"{len(bad)} read(s) denied; run tools/apply_agent_readonly.py --apply with the owner profile")


if __name__ == "__main__":
    check() if "--check" in sys.argv else apply("--apply" in sys.argv)
