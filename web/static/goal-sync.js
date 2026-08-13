(function exposeGoalSync(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.BigboxGoalSync = api;
})(typeof globalThis === "undefined" ? this : globalThis, function buildGoalSync() {
  const KINDS = Object.freeze([
    "goal_run_started",
    "goal_criterion_progress",
    "goal_audit_decision",
    "goal_next_wake",
    "goal_paused",
    "goal_blocked",
    "goal_complete",
  ]);

  function position(event) {
    const revision = Number(event?.revision || 0);
    const sequence = Number(event?.sequence || 0);
    return [
      Number.isFinite(revision) ? revision : 0,
      Number.isFinite(sequence) ? sequence : 0,
    ];
  }

  function signal(goal) {
    const audit = goal?.last_audit || {};
    return {
      status: goal?.status || "",
      continuation: goal?.continuation_status || "",
      decision: audit.decision || "",
      criteria: JSON.stringify(audit.criterion_evidence || {}),
      next: goal?.next_continue_at || "",
    };
  }

  function kinds(value) {
    const result = [];
    if (value.status === "complete") result.push("goal_complete");
    else if (value.status === "blocked") result.push("goal_blocked");
    else if (value.status === "paused") result.push("goal_paused");
    if (value.continuation === "running") result.push("goal_run_started");
    if (value.decision) result.push("goal_audit_decision");
    if (value.criteria !== "{}") result.push("goal_criterion_progress");
    if (value.next) result.push("goal_next_wake");
    return result;
  }

  class SequenceTracker {
    constructor() {
      this.seen = new Map();
    }

    accept(event) {
      if (!event?.goal_id) return true;
      const previous = this.seen.get(event.goal_id) || [-1, -1];
      const current = position(event);
      if (
        current[0] < previous[0]
        || (current[0] === previous[0] && current[1] <= previous[1])
      ) return false;
      this.seen.set(event.goal_id, current);
      return true;
    }
  }

  return {KINDS, SequenceTracker, kinds, signal};
});
