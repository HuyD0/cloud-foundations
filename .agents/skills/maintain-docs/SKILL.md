---
name: maintain-docs
description: Use for every addition, change, rename, fix or removal in any project, including setup, code, configuration, infrastructure, data, automation, design, dependencies and documentation. Keep beginner guides, examples, reference and support instructions accurate alongside the change. Also use for onboarding, handoffs and documentation reviews. For read-only work, report gaps without editing.
---

# Maintain repository documentation

Write for someone taking over the project tomorrow with no access to this conversation. They should
be able to explain one real example, get a safe first result, make a small change and recover from a
failure. Start with the task they came to do. Explain each new term in ordinary words when it first
matters and keep the exact names they will see in the code or on screen. Show the idea in action.
For example, if a setting counts the first try, explain that three attempts means one initial try
and at most two retries. A definition alone can leave the reader counting the wrong thing.

## Start with the change

1. Read the project instructions and follow the README as a newcomer. Find the existing guide,
   examples, tests and support notes for the affected area. For a new project, give the README a
   clear starting point and links as the material grows.
2. Compare what happened before with what will happen now. Trace one real action from its entry
   point through the relevant files and services to the result. Check what is saved, who can see
   it and which part owns each decision. Use the implementation, tests and actual configuration
   definitions as evidence. Distinguish defaults, optional settings and verified live behavior.
3. Search beyond the changed files for old and new names, paths, commands, screen labels,
   defaults and examples. Include scheduled jobs, clients, templates, diagrams and related
   repositories in scope. Check what still relies on the old behavior. Flag an unverified
   dependency or incompatible caller and its likely impact. Updating prose cannot fix that caller.

## Teach the affected parts

Use the following questions to decide what belongs in the existing guides. Keep a small change
small. Add missing context where a new reader would otherwise have to guess.

- **What is this for?** Explain the problem, who uses it, why the design works this way and one
  important trade-off. Walk through one concrete input, the decisions it triggers and the visible
  output. Link the real files or functions at the points where a reader would open them.
- **How do I try it?** Give the starting directory, prerequisites, versions, permissions, safe
  sample data, commands or clicks in order, and a result the reader can recognize. Explain why
  each consequential step is needed. Prefer a free local example. Label simulations, paid steps,
  writes and irreversible effects before the reader reaches them.
- **What can I change?** Walk through a small, reversible edit. Point to the source, affected
  callers and test. Show how to tell it worked and how to undo it. For settings, document names,
  allowed values, units, defaults, overrides and when a change takes effect as relevant.
- **How do I support it?** Start with the symptom. Give a safe first check, what each likely
  result means, where to look next, how to recover and how to confirm recovery. Cover access,
  data loss, backups, capacity, cost, monitoring, renewals and escalation where they matter.
  Say what evidence is safe to collect and which role owns the next step.
- **What about existing users?** For breaking changes, show before and after, supported versions,
  migration order, compatibility limits and recovery. Address saved data and old clients. Update
  release notes when the project uses them. Keep historical records clearly historical.

## Keep one current explanation

Edit the relevant source documents in the same change. Keep the short path from the README to
the deeper guide. Link to a single maintained explanation instead of copying it. Follow the
project's conventions for generated references, screenshots, translations and examples. Update
their inputs and regenerate where applicable. Remove stale instructions from current guides.
Use fictional values and placeholders. Keep credentials, private identifiers, personal data and
incident details out of examples and public history.

## Check the handoff

- Review the final changes, including new files and any relevant settings changed outside Git. Match each
  affected behavior to its guide and to evidence. Recheck old terms and follow changed links
  and headings from the README. Check command names and paths from the stated directory.
- Walk the beginner example using only the written steps. Run safe local checks and the project's
  relevant tests. Compare actual results with the guide, including a common failure and recovery
  when practical. Use stable success signals such as a passing check instead of a fixed test count.
  Never claim a live check, successful migration or beginner review that did not happen.
- If a check would require access, spending, publishing, deployment or destructive work beyond
  the request, describe the unverified part and the smallest safe next check. Continue the rest.
- Report the updated guide, what was verified and any remaining risk in the normal handoff.
  If all guidance remains accurate, say briefly what you checked and why no edit was needed.
  A private refactor may still break a linked path. Check before deciding. Avoid placeholder
  sections and empty changelog entries.

## Example of a change that reaches beyond the code

Suppose an export setting changes from `format` to `output_format` and the default changes from
CSV to JSON. Show how to choose CSV explicitly if supported. Try the old key, the new key and
neither key on sample data. Compare the actual output with what the next program accepts. A
weekly report can still expect CSV even when the export succeeds. Check the job and its reader
before declaring the migration complete. If they are outside scope, identify who needs to check
them before the next run and how to keep the existing report working.
