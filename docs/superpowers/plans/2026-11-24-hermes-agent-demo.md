# Replace the Demo Agent Runtime with Hermes

> **For agentic workers:** Execute inline in the current workspace; keep changes scoped to the demo Agent adapter and its tests.

**Goal:** Run the existing AI editing demo with NousResearch Hermes Agent handling user intent and proposing edits, while the existing FastAPI backend retains confirmation, task execution, HTML generation, validation, and result application.

**Architecture:** Use Hermes as the conversational Agent runtime behind the current demo API. Expose only a narrow, non-mutating edit-proposal capability to Hermes; the existing application owns immutable snapshots, user confirmation, and post-confirmation execution. Do not expose shell, filesystem, or unrelated Hermes tools.

**Tech Stack:** Hermes Agent, current FastAPI/React demo, Qwen OpenAI-compatible endpoint, existing pytest and Playwright suites.

---

### Task 1: Prove Hermes runtime integration

- Verify Windows runtime installation and Qwen-compatible model configuration.
- Verify custom tool registration and streamed text/tool events.
- Verify a tool can only create a pending proposal and cannot edit HTML before user confirmation.
- Stop before application changes if those properties cannot be demonstrated.

### Task 2: Add a narrow Hermes adapter

- Preserve the existing session API and UI event shapes.
- Map direct reply, clarification, and edit proposal outcomes.
- Keep authorization, snapshots, HTML mutation, validation, retry, and failure preservation in the existing backend.
- Whitelist only demo editing tools.

### Task 3: Verify behavior and compatibility

- Add tests before implementation for routing outcomes, pending proposal creation, confirmation gating, and provider/runtime errors.
- Run the full backend, frontend, and browser regression suites.
- Run a real-model smoke test only after local deterministic verification succeeds.
- Update startup instructions with the Hermes runtime prerequisite and restart the demo.
