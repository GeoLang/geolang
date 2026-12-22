# GeoLang

[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)

GeoLang is the FastAPI tool service for the platform's agent. Its source
catalogue contains 45 geospatial tools. `GET /tools` lists those available
on the current installation. The service streams chat events to ViewTopia over
AG-UI.
[Sibyl](https://github.com/GeoLang/sibyl) handles model calls and session history.

## Quick Start

Clone [Sibyl](https://github.com/GeoLang/sibyl) beside the GeoLang checkout.
From the GeoLang checkout, start both services with Docker Compose.

```sh
docker compose up -d --build
```

GeoLang listens on port 8080 and Sibyl on 8090. For chat, configure an
[OpenAI-compatible provider or a local model](docs/reference.md#configure).
The standalone Compose setup is for local development.

The tool catalogue is available before you configure a model. With
`jq` installed, inspect the routing tool's input schema.

```sh
curl -fsS http://127.0.0.1:8080/tools | jq '.tools[] | select(.name == "compute_route")'
```

## Documentation

- [Host setup and tests](docs/reference.md#run-the-api-server-on-the-host)
- [HTTP API and tool catalogue](docs/api_reference.md)
- [Platform integration and executor](docs/reference.md#platform-integration)
- [MCP for outside agents](docs/reference.md#mcp-for-outside-agents)
- [Architecture](docs/architecture.md) and [viewer integration](docs/viewer_integration.md)

## License

AGPL-3.0-or-later, see [LICENSE](LICENSE).

Copyright (C) 2026 Grok Image Compression Inc.
