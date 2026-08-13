# Browser and computer interaction evidence protocol

## Adapter-neutral contract

Interactive tools declare a surface (`browser` or `computer`) and operation kind:

- `observe`: screenshot, snapshot, accessibility tree, visible page content.
- `navigate`: open or navigate to a target; no previous observation is required.
- `act`: click, type, select, submit, mouse, keyboard, upload, or download.

The declaration is local metadata. An MCP server description cannot grant itself
trust or bypass Bigbox permissions.

## Evidence rule

Every successful observation stores a bounded, redacted receipt containing hashes
of arguments and result, tool identity, surface, run, call, and timestamp. Raw page
content, screenshots, typed text, and secrets are not duplicated into the receipt.

An `act` operation must link to a successful observation from the same run and
surface. Without one, the ToolGrant fails closed with
`interaction_observation_required`. Navigation is the only start operation exempt
from this precondition. Its side effects and approval still follow tool risk.

Every attempted navigation/action stores an action receipt with its preceding
observation ID, runtime Action Ledger ID, approval outcome, status, and result hash.
Restart reconciliation never replays an interaction automatically.

## Discovery

MCP remote tool names are conservatively classified by local markers. Unknown tools
remain ordinary MCP tools with mandatory approval and are not presented as browser
or computer control. Capability health reports a surface as ready only when at least
one live classified route exists.

## Tests

- Metadata inference must distinguish observation, navigation, and action.
- Same-run observation permits an action; a different run or surface does not.
- Receipts must not retain raw arguments or result content.
- Agent execution must block action-before-observation and expose evidence IDs in
  the tool trace.
