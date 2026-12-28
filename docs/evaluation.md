# Evaluation

```python
from eigenpal import EigenPalClient

client = EigenPalClient(project="finance-ops")

experiment = client.eval("invoice-extract", examples=["eur", "usd"])  # waits for scores
print(experiment.state, experiment.passed_count, experiment.failed_count)

automation = client.automations.get("invoice-extract")
for e in client.experiments.list(automation.id):
    print(e.id, e.avg_score)
detail = client.experiments.get(experiment.id)
```

`eval` evaluates what is live, or a released version (`"invoice-extract@1.4.0"` or `version=`). Evaluating local source with a local dataset is the CLI's job: it reads the project folder.

## Dataset reviews

```python
review = client.datasets.reviews.create(automation.id, title="Check totals", example_names=["eur", "usd"])
client.datasets.reviews.comment(review.id, "eur", text="Total includes VAT?", field="total")
client.datasets.reviews.get(review.id, wait=True)  # until closed
```
