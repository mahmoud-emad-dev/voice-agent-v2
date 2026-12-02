# ADR 0015: How voice work is executed: direct, delegated, specialist, stronger model (P11)

- Status: accepted
- Date: 2026-12-02
- Evidence: `tests/test_execution.py`, `tests/test_delegation.py`,
  `tests/test_delegation_authority.py`, `tests/test_voice.py`;
  measurements in [P11](../phases/P11.md)

## Context
Native voice was one realtime model holding the whole prompt and every tool. That is the
shortest path, and three things strain it: a tool that waits on another system leaves silence,
the surface grows with every capability, and a harder case gets the same small model as a
greeting. P10 left three seams for this: the role profile, its model tier, and `WorkflowPort`.

## Decision
- **Three modes, one core.** `direct`: the voice model calls the shop's tools itself.
  `hybrid`: a small voice front talks and has one tool, `delegate`; the backend does all the
  work. `auto`: quick tools stay direct; work that waits on the shop's order system or has a
  specialist is delegated. `direct` is the default and is unchanged.
- **The front asks, the application decides.** A `delegate` call carries a kind of work, a
  request in words, and whether an earlier request is still wanted. Tenant, site, visitor,
  session, tools, role, specialist and model come from the application. The front's wording
  reaches the worker as a hint beside the visitor's transcript, never as the visitor's words.
- **Delegated work is an ordinary turn** (`TurnService.delegated`): the same context, tools,
  workflows, authority and records as a typed turn, with the role already chosen. It stores no
  message; the voice session stores what was said.
- **The result is facts, not a model's word for them.** `DelegatedResult` carries the tools'
  verified results with the answer. An answer stating a number that no fact and no word of the
  visitor contains is withheld, and the front gets the facts alone. An amount of money must
  come from the facts: a price the visitor says they heard is not evidence.
- **A shop's yes is read for what it covers.** Its check of a return sees the order, the dates
  and the quantity, not the product. When the visitor mentions its condition (opened, used), a
  yes is marked as not certain, which is also a reason to escalate.
- **A policy of plain rules picks the path** (`ExecutionPolicy`) and names its reason in the
  records. No model is asked and there is no complexity score.
- **A specialist is a profile, not an agent**: its own instructions, evidence loaded before it
  starts, a narrow tool set, more tool rounds, an escalation tier. The first is
  `support_returns`. A role is a slice of the single agent for an ordinary turn; a specialist
  is asked on purpose for a narrow, harder kind of work. It reaches workflows only through
  their port, so which engine runs them is not its concern.
- **A stronger model at most once per task**, and only for a specialist: when its first attempt
  failed, timed out or is doubtful by a checkable fact, or when the same kind of work already
  failed in this conversation. Tiers are configuration; only the model changes.

```text
                 direct                                  hybrid / auto
visitor <-> realtime model <-> ToolRunner     visitor <-> realtime front --delegate--> Delegations
                                  |                           ^                            |
                                  |                           |                     ExecutionPolicy
                                  |                           |              role | specialist | + strong model
                                  |                           |                            |
                                  |                    DelegatedResult <-- checked -- TurnService.delegated
                                  |                                                        |
                                  +---------> the same tools, retrieval, workflows, authority <--+
```

## Waiting, interrupting, staleness
`delegate` uses the provider's non-blocking calls: the front keeps listening and talking. The
provider has no notion of a result nobody wants any more. Given a late one it volunteered it
("by the way, your order...") after the visitor had said to forget it. So the application owns
that:

| Event | What happens |
|---|---|
| the wait passes `filler_after_s` and the model said nothing | one fixed, true phrase ("one moment, checking that"), once |
| the visitor calls it off, or plainly turns to another subject | the job is cancelled and its call closed silently |
| a new request | replaces the earlier one, unless the front says both are wanted |
| two requests in one turn | both run, each answered under its own id |
| a result lands while the visitor is speaking | held until they finish; their words may end the wait for it |
| the provider connection is replaced | the result goes to the new connection as a note, if still wanted |
| the visitor answers a return or cart card | the front is told the stored outcome once, even when the click came before the result did, so it cannot claim to have stopped what was sent |
| the browser connection ends | the jobs are cancelled; nothing crosses to the next connection |

**Cancelling is not undoing.** Stopping a job stops its model and tool calls. A return or a
cart line is sent only by the visitor's click, outside any job, so a click already made stands.

## What authority each path has
The same. The front cannot widen it: there is no field for it, and the kind of work it names
picks the role but is not a permission, so a mislabelled request still finds its tool. A
specialist has fewer tools than the single agent, and a stronger model gets exactly its
specialist's tools. A prepared return still waits for the click, and an attempt that prepared
one is never repeated.

## Consequences
- A delegated request costs a second model's turn and its latency; that is the price of a small
  front and of work that can be interrupted. `direct` pays neither.
- The modes apply to the native lane. Typed and cascade turns already run in the backend, with
  P10's roles.
- The spoken check is a floor: it sees digits, not numbers spoken as words, and not a wrong word.
- Delegated tools may wait longer (`tool_timeout_s`) than direct ones, inside one deadline for
  the whole job: the visitor is not held in silence meanwhile.
- A connection keeps its mode for its life: the provider fixes the prompt and tools at the start.

## Revisit when
A site's tools or capabilities outgrow one prompt; most requests wait on slow systems; a second
specialist shows the profile is not enough; or the provider can drop a call nobody waits for.
