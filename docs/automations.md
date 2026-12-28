# Automations

Workflows and agents are automations, named by their folder in the project. The project's files live in Git; the SDK reads what is live and drives releases, as the CLI does.

```python
from eigenpal import EigenPalClient

client = EigenPalClient(project="finance-ops")

page = client.automations.list()
automation = client.automations.get("invoice-extract")
status = client.status()  # what each environment runs
```

## Inspect triggers and deliveries

Use the same calls for an agent or a workflow. `triggers` reports which triggers
are active. `settings.triggers` holds the options declared in code, including
paused aliases and mappings. Settings can be absent before the first live build.
Edit them in `agent.ts` or `workflow.ts` and release the project.

The client adds its configured project to these calls. For an automation of
another project, pass `project` in every call, also when you pass the automation
id: an id is only found in its own project.

```python
project = "finance"
intake = client.automations.get("intake", project=project)
print(intake.triggers.email)
if intake.settings and intake.settings.triggers.email:
    print(intake.settings.triggers.email.input_mapping)

for alias in client.automations.email.list(intake.id, project=project):
    print(alias.email, alias.receives)
    recent = client.automations.email.deliveries(intake.id, alias.id, project=project)
    for delivery in recent.data:
        print(delivery.status, delivery.run_id)
        if delivery.run_id and delivery.status == "reply_failed":
            run = client.runs.get(delivery.run_id)
            if run.trigger.email:
                print(run.trigger.email.reply_outcome, run.trigger.email.reply_error)
```

Use an organization key belonging to a person or service account for webhook
calls. Editors can read the latest 50 deliveries. Managers can check which
credentials exist with `client.webhooks.get` and send test events.
**A matching test event starts a real run as the caller** and can have side
effects. It skips sender authentication and deduplication. Test the connection
from the sending service to check both.

```python
hooks = client.webhooks.deliveries(intake.id, project=project)
test = client.webhooks.test(intake.id, project=project, body={"event": "invoice"})
print(len(hooks.data), test.outcome, test.run_id)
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
client.email_servers.set(
    "billing",
    transport="smtp",
    host="smtp.acme.test",
    from_email="ops@acme.test",
    from_name="Billing",
)
```

`client.email_servers.set` creates the server or updates the one of that name. When you update an SMTP server and leave out `port` and `security`, the stored ones stay. Name both when you change the host or `security`. A new port alone also asks for `security` when the two rarely go together, such as port 465 on a `starttls` server.
