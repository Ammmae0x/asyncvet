# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Security Model of `asyncvet`

`asyncvet` is a static analyzer and test-time runtime guard:

1. **Read-Only Static Analysis**: The static analyzer (`asyncvet check`, `asyncvet baseline`) uses Python's `ast` and `tokenize` modules only. It **never** imports, executes, `eval()`s, or compiles scanned files, preventing untrusted target repositories from executing top-level code during scans.
2. **Resource Bounds**: Path traversal tracks resolved directory realpaths to resist symlink cycles, and files larger than `max-file-size-bytes` (default `2 MiB`) are safely skipped to prevent unbounded memory growth.
3. **Output Safety**: GitHub workflow command formatters escape `%`, `\r`, `\n`, `:`, and `,` to prevent annotation injection.
4. **Zero Runtime Dependencies**: Eliminates third-party supply-chain risk at runtime.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for suspected security vulnerabilities.

Instead, report vulnerabilities via:
- GitHub Security Advisories (**Security -> Advisories -> Report a vulnerability**) on `Ammmae0x/asyncvet`, or
- Email: `a.mmar067a.mmar067@gmail.com` with subject `[SECURITY] asyncvet: <brief summary>`.

Please include:
- Affected version and Python version
- Steps or a minimal file to reproduce the issue
- Potential impact (e.g., symlink escape, SARIF/workflow injection, denial of service on malformed AST)

We aim to acknowledge reports within **72 hours** and publish a coordinated fix + advisory as quickly as possible.
