# AGENTS.md

- Spike/slice 0 only. Blood pre-alpha, 0.0.24 pinned; TLS/crypto unaudited.
- Kirim = lightweight Postman alternative (Astra Pro design, docs/Kirim-Design.html
  is the official UX reference — do not redesign). CLI-first per Astra High R2.
- Expected contract comes from request/baseline files only, never derived
  from the actual response. Secrets by env-var reference only, never printed.
- Bearer requires HTTPS or loopback HTTP; literal `Authorization` is rejected. HTTPS uses unaudited Blood 0.0.24 `pkg/tls`; libcurl FFI is a milestone.
- Publish/push/deploy/spend = Rizky approval. Review gate 95 before merge/publish.
- `blood check` + `blood test` + smoke.py before commit.
