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
