# Agent role policies

Inline policies for the `slay-my-stats-gamma-site-publisher` role. They are applied by hand
with the owner profile (the role is not defined in the CDK stack), so these files are the
record of what is attached.

Files that name the AWS account in an ARN use the placeholder `ACCOUNT_ID`. Fill it in
before applying, for example:

```powershell
(Get-Content infra/iam/site-agent-dynamodb-routine.json -Raw) -replace 'ACCOUNT_ID', '<your account id>' |
  Set-Content "$env:TEMP\policy.json"
aws iam put-role-policy --role-name slay-my-stats-gamma-site-publisher `
  --policy-name <policy name> --policy-document file://$env:TEMP/policy.json
```

## Read access

All reads come from two managed policies on the role, so a denied read should never need a
new per-resource grant:

- AWS's `ReadOnlyAccess`: every service and bucket in the account, gamma and prod.
- `slay-my-stats-agent-readonly` ([site-agent-readonly.json](site-agent-readonly.json)): denies
  reading secret values, which `ReadOnlyAccess` would otherwise allow: SSM parameters, Secrets
  Manager, `cloudformation:GetTemplate` and `cloudfront:GetFunction` (the templates and the
  CloudFront gate's code still contain the keys).

`python tools/apply_agent_readonly.py --check` tests the access as the agent role.

Lambda environment variables hold only SHA-256 fingerprints of the origin secret and gamma's
session key, but still use `--query` with `get-function`, `get-function-configuration` and
`list-functions`. The origin secret is still visible in CloudFront's distribution config
(`list-distributions`, `get-distribution`), so always use `--query` there too.
