# FastAPI Service Integration Example

This example demonstrates a classic multi-file async outage bug where an async HTTP route delegates to a synchronous helper in `legacy_billing.py` that calls `requests.post(...)`.

- Single-function linters (`ruff`, `flake8-async`) report **0 errors** on `buggy_app.py`.
- `asyncvet` traces the cross-file call graph and emits `AV002` with the exact hop-by-hop chain:

```bash
asyncvet check examples/fastapi_service/buggy_app.py examples/fastapi_service/legacy_billing.py
asyncvet check examples/fastapi_service/fixed_app.py
```
