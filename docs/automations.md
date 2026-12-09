# Automations

Workflows and agents are automations, named by their folder in the project. The project's files live in Git; the SDK reads what is live and drives releases, as the CLI does.

```python
page = client.automations.list()
automation = client.automations.get("invoice-extract")
status = client.status()  # what each environment runs
```

## Release, promote, rollback

```python
operation = client.release("minor", notes="Higher limit")  # as `eigenpal release`
print(operation.state, operation.result.version if operation.result else operation.error)
promotion = client.promote("1.4.0", environment="production")
client.rollback("1.3.2")

for r in client.releases.list():
    print(r.version)
client.releases.withdraw("1.4.0")
```

`release` and `promote` start an operation on the server and poll it until it ends: `operation.state` is `succeeded` (what it made is in `operation.result`), `failed` (`operation.error`) or `waiting` (a person must merge the request; the server goes on by itself once it is merged). `operation.steps` shows the progress. `wait=False` returns the operation at once; read it again with `client.api("GET", f"/v1/projects/{operation.project.id}/operations/{operation.id}")`. `rollback` answers when it is done. `dry_run=True` returns the plan and changes nothing. In a library there is no confirmation: the call is the yes.

## Variables and organization settings

```python
client.variables.set("OPENAI_KEY", value=secret, secret=True)
client.email_servers.set("billing", transport="smtp", host="smtp.acme.test", from_email="ops@acme.test")
```
