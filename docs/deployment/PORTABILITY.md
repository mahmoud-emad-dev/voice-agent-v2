# Portability: moving the service to another host

Moving the agent to another host is a deployment task, not an application rewrite. This note says
what the application expects from a host, what runs today, and what would change elsewhere.

## The model
```text
application (src/vagent: turns, tools, retrieval, model ports)
  -> artifact: a release folder from `git archive` + `uv.lock` (deploy/), or the container image (Dockerfile)
  -> configuration: VAGENT_* environment variables, one settings file per deployment (deploy/vagent.env.example)
  -> external dependencies: model provider, embedding provider, tracing backend (OTLP/HTTP)
```

What the application needs from any host:
- one process (uvicorn, one worker: sessions and carts live in process memory);
- one writable folder for state (turn ledger, resource ledger, vector cache), set by the
  `*_LEDGER_PATH` and `VECTOR_DIR` settings;
- outbound HTTPS to the providers it is configured for;
- something in front that terminates TLS and, if it hides the visitor's address, sets a client-IP
  header (`VAGENT_HTTP__CLIENT_IP_HEADER`) from an address listed in `VAGENT_HTTP__TRUSTED_PROXIES`;
- a readiness probe on `/health/ready` (liveness: `/health/live`).

The application code holds no host names, IP addresses, server paths or provider accounts. The only
edge-specific value is the default client-IP header name (`CF-Connecting-IP`), and it is a setting.

## Today
A rented VPS (currently Contabo, KVM) runs two system containers (Incus), one per deployment
(staging and production). In each, systemd runs the service from a release folder (`deploy/vagent.service`,
`deploy/release.sh`) next to a self-hosted Phoenix for traces. A Cloudflare tunnel carries traffic from
the edge to each container; no port is open on the VPS. Both deployments run the same release; only
their settings files differ.

## Another host
| Concern | Today | AWS (example) | Another VPS (Hetzner or similar) |
|---|---|---|---|
| Compute | Incus container + systemd | ECS/Fargate task from the image, or EC2 with the same systemd unit | same as today, or the image under Docker |
| Edge, TLS | Cloudflare tunnel | Cloudflare can stay in front; or an ALB (and CloudFront) | Cloudflare tunnel, or a reverse proxy (Caddy/nginx) |
| Client IP | `CF-Connecting-IP` from the tunnel | the load balancer's header (`X-Forwarded-For`) and its address range as trusted proxy | the proxy's header and address |
| Secrets | root-only settings file per deployment | Secrets Manager / SSM parameters injected as environment variables | root-only settings file |
| State folder | container disk | EBS volume or EFS (Fargate: a mounted volume; the vector cache is rebuilt if lost) | local disk |
| Sessions database (later) | none yet (in memory) | RDS PostgreSQL | managed or local PostgreSQL |
| Traces, logs | Phoenix per deployment, journald | Phoenix in its own task, or another OTLP backend; CloudWatch Logs | Phoenix, journald |
| Deploy, rollback | release script: new folder, switch link, readiness check, switch back on failure | new task definition revision, health-checked rollout, roll back to the previous revision | release script as today |

What does not change: `TurnService`, `ToolRunner` and the tools, retrieval, the model and embedding
ports, the domain and application code, the HTTP API, the widget. A move changes settings and the
deployment wrapper only.

A move to AWS is planned, and nothing in the application depends on it. A move is worth it when a requirement does
(region, compliance, scale beyond one machine, managed database), not before.

## Limits that move with the application
- One worker per deployment while sessions are in memory: scaling out needs shared session storage first.
- The free-tier model keys limit throughput before the host does; a bigger host does not raise them.
