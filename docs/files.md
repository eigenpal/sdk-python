# Files

A run input can be a value or a file: a `Path`, an open binary file, or `{"content": bytes, "filename": "a.pdf", "mime_type": "application/pdf"}`. Bytes in memory need the filename: the file type is read from it.

```python
from pathlib import Path

from eigenpal import EigenPalClient

client = EigenPalClient(project="finance-ops")

client.run("invoice-extract", {"document": Path("invoice.pdf")})
```

Small files travel in the run request (multipart). When the files together would pass `multipart_max_bytes` (4.5 MiB by default), the largest are uploaded first and sent as `{"$fileId": ...}`. Self-hosted installations without a body limit can pass `multipart_max_bytes=None`.

## Reusable files

```python
from pathlib import Path

file = client.files.upload(Path("policy.pdf"))
client.run("claims-check", {"policy": {"$fileId": file.id}})
data = client.files.download(file.id)
client.files.delete(file.id)
```

`files.upload` picks the transport the server offers (one form, a signed PUT, multipart parts or app-server chunks) and resumes or aborts the session safely.
