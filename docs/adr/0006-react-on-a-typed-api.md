# 0006. The dashboard is React on a typed, read-only API

**Status:** accepted, built in S6 and S8

## Context

The brief asks for access to the latest Markdown files, the logs and the database. The first dashboard (S6) was server-rendered HTML with no JavaScript. It was safe and simple, but it could not show charts, filter without reloading, or present a quote's audit trail clearly, and each page mixed queries with HTML strings.

## Decision

- A **read-only JSON API** under `/api/` with Pydantic response models. The OpenAPI document is generated from them.
- A **React and TypeScript (strict)** app built with Vite and Tailwind CSS, using TanStack Query and React Router. FastAPI serves the built files under `/app/`; there is one process and one port.
- **TypeScript types are generated** from the OpenAPI document. A backend test and a CI step fail if the API and the frontend types drift apart.
- A strict Content-Security-Policy: only this site's own scripts and styles, nothing inline. Raw HTML is never rendered, and a lint rule forbids `dangerouslySetInnerHTML`.
- The server-rendered pages were removed once the app covered them, so there is one interface to maintain.

## Consequences

- A change to a response model that the frontend does not follow breaks CI instead of the page.
- Building the dashboard needs Node.js 22. Without a build, `/app/` says how to make one; the API, report downloads and CSV work regardless.
- There is no login; the server binds to localhost ([SECURITY.md](../../SECURITY.md)).
