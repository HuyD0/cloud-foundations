# One set of verbs for everything here. WHAT says which folder; make help lists them.
# GitHub runs these same commands. Infrastructure is handled by stack.sh, code by its own Makefile.

SHELL := /bin/bash
.DEFAULT_GOAL := help

# Found by looking, so a new folder needs no change here or in the workflows.
TERRAFORM := $(sort $(patsubst %/versions.tf,%,$(wildcard */versions.tf)))
SERVICES  := $(sort $(patsubst %/Makefile,%,$(wildcard services/*/Makefile)))

# A slash at the end, as the Tab key leaves it, does not matter.
override WHAT := $(patsubst %/,%,$(WHAT))
FOLDERS := $(filter-out all,$(WHAT))
SERVICE := $(filter $(SERVICES),$(WHAT))

# Runs the Python scripts with the versions they name. GitHub has pipx, which fetches it.
UV := $(or $(shell command -v uv),pipx run uv==0.12.24)
# The same version everywhere, so a script cannot pass here and fail on GitHub.
SHELLCHECK := koalaman/shellcheck:v0.12.0@sha256:58f379f5dc85dd049c9795f66706745f7cf9c8638f5149f4a5b87c0d42de4149
# That same version, installed by tools/cloud-setup.sh, needs no Docker. Any other version is not used.
SHELLCHECK_RUN = $(if $(shell shellcheck --version 2>/dev/null | grep -x 'version: 0.12.0'),shellcheck,docker run --rm --volume "$(CURDIR):/mnt:ro" $(SHELLCHECK))

# Codex's cloud machines come with an empty /tmp/.git. Private test files are refused inside anything like a
# repository, and rightly so, which makes /tmp unusable there. Use a folder in the home folder instead.
TMP_REPO := $(wildcard /tmp/.git)
ifneq ($(TMP_REPO),)
ifeq ($(TMPDIR),)
export TMPDIR := $(shell mkdir -p "$(HOME)/.cache/check-tmp" && echo "$(HOME)/.cache/check-tmp")
endif
endif

# On GitHub nobody can type yes: the approval happened there. That way also refuses to delete anything.
APPLY := $(if $(filter true,$(GITHUB_ACTIONS)),deploy,up)

include scripts/issues.mk

.PHONY: help folders check plan deploy rollback destroy logs sync query sync-auto alpha alpha-auto bootstrap settings-save settings-restore named one-kind

help:
	@echo "make ci-review                        check the folder routes without cloud access"
	@echo "make gateway-billing-mcp             on-demand read-only billing tools over stdio"
	@echo "make gateway-retention TRACE_RETENTION_DAYS=90   preview local trace expiry"
	@echo "make gateway-stage / gateway-check   see local/gateway/README.md for the separate approval steps"
	@echo "make gateway-tester-check            validate staged tester settings offline"
	@echo "make gateway-tester-send             confirm one paid provider check on the installed release"
	@echo "make gateway-review                  stage main and run free checks only, without switching"
	@echo "make gateway-watch                   wait for passing main, then offer the normal no-model switch"
	@echo "make gateway-deliver                 check main and ask before switching, no model calls"
	@echo "make gateway-deliver-tested          choose paid model tests and approve each before switching"
	@echo "make gateway-rescue                  restore the prior gateway after an interrupted delivery"
	@echo "make check    [WHAT=folder]            offline checks; without WHAT, all of them"
	@echo "make plan     [WHAT=folder]            what a deploy would change"
	@echo "make deploy    WHAT=folder             make it live; asks first"
	@echo "make rollback  WHAT=service TO=commit  go back to an earlier build; asks first"
	@echo "make destroy   WHAT=folder             remove infrastructure; asks first"
	@echo "make logs     [ID=...] [SINCE=7d]      what went wrong in a service lately, or one request"
	@echo "make sync                              copy the AI traces from Databricks to this Mac"
	@echo "make query     [SQL='from calls']      query that copy; costs nothing (docs/TRACES.md)"
	@echo "make sync-auto [OFF=1]                 look daily and fetch only new rows, or stop"
	@echo "make alpha    [AGAIN=1]                send labelled pull requests to the alpha apps now (docs/ALPHA.md)"
	@echo "make alpha-auto [APPS=...] [KEY=...] [OFF=1]     do that by itself, every 5 minutes, or stop"
	@echo "make issues                            open problems; issues-find FIND=word searches them (docs/ISSUES.md)"
	@echo
	@echo "make course-beta-tables-plan         check the isolated Beta plan (see course-beta-tables/README.md)"
	@echo "make course-tables-rehearse          test private Alpha code in Azurite (see course-tables/README.md)"
	@echo "make course-prepare / course-build      local PostgreSQL and image (see local/course/README.md)"
	@echo "make course-up / course-check          reconcile and verify the private course on the Mac"
	@echo "make family-hub-prices                install the approved local flyer check (prices-stop to remove)"
	@echo "make family-tables-plan               review separate storage (see family-tables/README.md)"
	@echo "make family-hub-check                 check the authenticated Mac origin and public discovery"
	@echo "make course-beta-verify                check beta TLS, sign-in, isolation and tunnel rules"
	@echo "make course-tunnel-check              verify the isolated connector and its default 404"
	@echo "make course-open / course-backup       sign in on localhost or save a private dump"
	@echo "make database-check                   check the shared database and the age of its backups"
	@echo "make database-rehearse                practise its setup and Daily Drill's move with made-up data"
	@echo "make database-family-rehearse         practise Family Hub's move to it with made-up data"
	@echo "make local-dashboard                   open Argo CD Core on loopback for 30 minutes"
	@echo "make local-up                          create or update the Mac cluster at this published commit"
	@echo "make local-follow                      opt in to tracking the shared repo's main branch"
	@echo "make local-start / local-stop          resume or pause this Mac cluster"
	@echo "make local-status / local-check        see the running revision or test the local page"
	@echo "make local-open                        serve the page on this Mac at http://127.0.0.1:18080"
	@echo
	@echo "make bootstrap                         once: state storage and GitHub's settings"
	@echo "make settings-save                     copy your ignored settings files to Azure"
	@echo "make settings-restore                  get back the ones missing on this computer"
	@echo
	@echo "Infrastructure: all $(TERRAFORM)"
	@echo "Services:       $(SERVICES)"

.PHONY: course-tables-inspect course-tables-move course-tables-open course-tables-undo
course-tables-inspect course-tables-move course-tables-open course-tables-undo:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script local/course/tables/cutover.py $(@:course-tables-%=%) --repo "$$COURSE_REPO" --commit "$$COURSE_REVISION" $(if $(filter yes,$(APPROVED)),--owner-approved)

BETA_MOVE := $(addprefix course-beta-tables-,move undo open)
.PHONY: course-beta-tables-copy $(BETA_MOVE)
course-beta-tables-copy:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script local/course/tables/beta_copy.py --repo "$$COURSE_REPO" --revision "$$COURSE_REVISION" --digest "$$COURSE_DIGEST" $(if $(filter yes,$(APPROVED)),--approved-snapshot)
$(BETA_MOVE):
	@python3 -IB tools/mac_job.py $(UV) run --offline --script local/course/tables/beta_move.py $(@:course-beta-tables-%=%) --repo "$$COURSE_REPO" --commit "$$COURSE_REVISION" --digest "$$COURSE_DIGEST" $(if $(filter yes,$(APPROVED)),--owner-approved)

BETA_TABLE_COMMANDS := $(addprefix course-beta-tables-,keys plan apply configure)
.PHONY: $(BETA_TABLE_COMMANDS) course-beta-tables-probe
$(BETA_TABLE_COMMANDS):
	@python3 -IB local/course/tables/setup.py --beta $(@:course-beta-tables-%=%)
course-beta-tables-probe:
	@$(UV) run --offline --script local/course/tables/records.py probe --beta --repo "$$COURSE_REPO" --revision "$$COURSE_REVISION"

COURSE_TABLE_COMMANDS := course-tables-keys course-tables-plan course-tables-apply course-tables-configure
.PHONY: $(COURSE_TABLE_COMMANDS) course-tables-rehearse course-tables-probe
$(COURSE_TABLE_COMMANDS):
	@python3 -IB local/course/tables/setup.py $(@:course-tables-%=%)
course-tables-rehearse:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script tests/course-tables-rehearsal.py "$$COURSE_REPO" "$$COURSE_REVISION"
course-tables-probe:
	@$(UV) run --offline --script local/course/tables/records.py probe --repo "$$COURSE_REPO" --revision "$$COURSE_REVISION"

TABLE_COMMANDS := family-tables-keys family-tables-plan family-tables-apply family-tables-configure
.PHONY: $(TABLE_COMMANDS)
$(TABLE_COMMANDS):
	@python3 -B local/family-hub/table_setup.py $(@:family-tables-%=%)

FAMILY_COMMANDS := family-hub-tables-probe family-hub-tables-switch family-hub-prices family-hub-prices-stop family-hub-prepare family-hub-migrate family-hub-install family-hub-route family-hub-check family-hub-stop family-hub-backup
.PHONY: $(FAMILY_COMMANDS)
$(FAMILY_COMMANDS):
	@python3 -B local/family-hub/control.py $(@:family-hub-%=%)

# The shared database on the Mac (local/database/README.md). Only check and rehearse need no approval.
DATABASE_COMMANDS := $(addprefix database-,install upgrade check backup timer-on timer-off)
DATABASE_DRILL := $(addprefix database-drill-,people move open undo clear)
.PHONY: $(DATABASE_COMMANDS) $(DATABASE_DRILL) database-rehearse
$(DATABASE_COMMANDS):
	@python3 -IB local/database/control.py $(@:database-%=%) $(if $(filter yes,$(APPROVED)),--owner-approved)
$(DATABASE_DRILL):
	@python3 -IB tools/mac_job.py $(UV) run --offline --script local/database/alpha.py $(@:database-drill-%=%) $(if $(AGREED),--agreed "$$AGREED") $(if $(COURSE_REPO),--repo "$$COURSE_REPO") $(if $(filter yes,$(APPROVED)),--owner-approved)
# Family Hub's move. HUB_REPO is its checkout, for the practice run only: a real move uses the installed release.
DATABASE_FAMILY := $(addprefix database-family-,move open undo restore clear)
.PHONY: $(DATABASE_FAMILY) database-family-rehearse database-family-practise database-family-practise-test
$(DATABASE_FAMILY):
	@python3 -IB tools/mac_job.py python3 -IB local/database/household.py $(@:database-family-%=%) $(if $(AGREED),--agreed "$$AGREED") $(if $(filter yes,$(APPROVED)),--owner-approved)
database-family-rehearse:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script tests/household-rehearsal.py "$$HUB_REPO" "$$HUB_REVISION"
# On a copy of one real backup. Prints only counts, pass or fail. Needs the owner's yes.
database-family-practise:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script tests/household-rehearsal.py "$$HUB_REPO" "$$HUB_REVISION" --real-backup "$${BACKUP:-newest}" $(if $(filter yes,$(APPROVED)),--owner-approved)
# The command above on made-up files only: it says nothing it should not, and leaves nothing behind.
database-family-practise-test:
	@python3 -IB tools/mac_job.py python3 -IB tests/household-practise-test.py "$$HUB_REPO" "$$HUB_REVISION"
database-rehearse:
	@python3 -IB tools/mac_job.py $(UV) run --offline --script tests/database-rehearsal.py "$$COURSE_REPO" "$$COURSE_REVISION"

COURSE_COMMANDS := course-init course-restore course-prepare course-build course-up course-check course-open course-backup
COURSE_COMMANDS += course-tunnel-prepare course-tunnel-stage course-tunnel-up course-tunnel-check
COURSE_COMMANDS += course-beta-prepare course-beta-init course-beta-restore course-beta-check course-beta-backup course-beta-up course-beta-connect course-beta-verify course-beta-tls
.PHONY: $(COURSE_COMMANDS)
$(COURSE_COMMANDS):
	@local/cluster.sh $@

LOCAL_COMMANDS := local-up local-follow local-start local-stop local-check local-status local-open local-dashboard
.PHONY: $(LOCAL_COMMANDS)
$(LOCAL_COMMANDS):
	@local/cluster.sh $(@:local-%=%)

# For tools/changed-folders.sh.
folders:
	@echo $(TERRAFORM) $(SERVICES)

# --- Checks: no sign-in, and nothing is changed ---

.PHONY: ci-review
ci-review:
	@python3 -IB .ci/review.py

# Keep one Mac reservation across all selected folders, including recursive makes.
.PHONY: check-all
check:
	@python3 -IB tools/mac_job.py $(MAKE) --no-print-directory -j1 check-all
check-all: $(addprefix check/,$(or $(FOLDERS),scripts $(TERRAFORM) $(SERVICES)))

.PHONY: check/scripts $(addprefix check/,$(TERRAFORM) $(SERVICES))

check/ci-jobs: check-ci-dispatch
.PHONY: check-ci-dispatch
check-ci-dispatch:
	python3 -IB ci-jobs/tests/dispatch_test.py

check/scripts:
	$(SHELLCHECK_RUN) $$(git ls-files --cached --others --exclude-standard '*.sh')
	python3 -IB tests/repo-test.py
	tests/stack-test.sh
	tests/make-test.sh
	tests/local-test.sh
	$(UV) run -q --script tests/course-test.py
	$(UV) run -q --script tests/course-tunnel-test.py
	$(UV) run -q --script tests/course-beta-test.py
	python3 -IB tests/course-release-test.py
	python3 -IB tests/course-tables-test.py
	$(UV) run -q --script tests/course-tables-switch.py
	$(MAKE) --no-print-directory issues-check
	$(UV) run -q --script tests/traces-test.py
	$(MAKE) --no-print-directory gateway-billing-test
	$(UV) run -q --script tests/alpha-test.py
	python3 -B tests/runner-test.py
	python3 -B tests/family-hub-test.py
	$(UV) run -q --script tests/database-test.py
	python3 -IB tests/household-test.py

$(addprefix check/,$(TERRAFORM)): check/%:
	@tools/check-terraform.sh $*

$(addprefix check/,$(SERVICES)): check/%:
	@$(MAKE) -C $* check

check/%:
	@echo "Unknown folder: $*. See: make help" >&2; exit 2

# --- The rest signs in as you ---

# Deploying or destroying everything has to be asked for by name.
named:
	@test -n "$(WHAT)" || { echo "Say what: make $(MAKECMDGOALS) WHAT=<folder>, or WHAT=all for all infrastructure. See: make help" >&2; exit 2; }

one-kind:
	@test -z "$(SERVICE)" || test "$(words $(WHAT))" = 1 || { echo "Name a service on its own." >&2; exit 2; }

plan: one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) plan,./stack.sh plan $(FOLDERS))

deploy: named one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) deploy,./stack.sh $(APPLY) $(FOLDERS))

rollback: named one-kind
	@$(if $(SERVICE),$(MAKE) -C $(SERVICE) rollback TO="$(TO)",echo "Infrastructure has no rollback: undo the commit and deploy again." >&2; exit 2)

destroy: named one-kind
	@$(if $(SERVICE),echo "A service has nothing of its own to destroy. Name the infrastructure it runs on." >&2; exit 2,./stack.sh down $(FOLDERS))

# With one service there is nothing to choose.
LOGS_OF := $(or $(SERVICE),$(if $(filter 1,$(words $(SERVICES))),$(SERVICES)))
logs: one-kind
	@test -n "$(LOGS_OF)" || { echo "Say which service: make logs WHAT=<one of: $(SERVICES)>" >&2; exit 2; }
	@$(MAKE) --no-print-directory -C $(LOGS_OF) logs ID="$(ID)" SINCE="$(SINCE)" ALL="$(ALL)"

sync:
	@tools/traces.py sync

# Through the environment, so that quotes in the SQL survive, and as typed, so that a $ does too.
export SQL
query: override SQL := $(value SQL)
query: export OFFLINE := $(OFFLINE)
query:
	@tools/traces.py query

sync-auto:
	@tools/traces.py auto $(if $(OFF),off)

alpha:
	@tools/alpha.py run $(if $(AGAIN),again)

alpha-auto:
	@KEY="$(KEY)" tools/alpha.py auto $(if $(OFF),off,$(APPS))

bootstrap:
	@./stack.sh bootstrap

settings-save settings-restore:
	@./stack.sh settings $(@:settings-%=%)

# Independent steps. Installing the worker never creates a DNS record.
DELIVERY_ACTIONS := gateway-review gateway-deliver gateway-deliver-tested gateway-rescue gateway-watch
.PHONY: $(DELIVERY_ACTIONS)
$(DELIVERY_ACTIONS):
	@UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never $(UV) run --offline --no-project --python 3.12 --with-requirements local/gateway/requirements.txt python -IB local/gateway/delivery.py $(@:gateway-%=%)

GATEWAY_ACTIONS := stage prepare renew bind revert-cert database recover backup install rollback
GATEWAY_ACTIONS += check tester-check tester-send logs stop uninstall create connect dns retention expire
.PHONY: $(addprefix gateway-,$(GATEWAY_ACTIONS)) gateway-db-test
$(addprefix gateway-,$(GATEWAY_ACTIONS)):
	@$(UV) run --offline --no-project --python 3.12 --with-requirements local/gateway/requirements.txt python -IB local/gateway/control.py $(@:gateway-%=%)
gateway-db-test:
	@python3 -IB tools/mac_job.py $(UV) run --offline --no-project --python 3.12 --with-requirements local/gateway/requirements.txt python -IB tests/gateway-database.py

.PHONY: gateway-credits
gateway-credits:
	@tools/traces.py credits

# Stdio is exclusively MCP messages. Only use an already cached runtime here.
BILLING := local/gateway/billing
BILLING_PY := $(UV) run -q --no-project --python 3.12 --with-requirements $(BILLING)/requirements.txt python -IB
.PHONY: gateway-billing-mcp gateway-billing-test gateway-billing-pin gateway-billing-observe
gateway-billing-mcp:
	@UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never $(BILLING_PY) $(BILLING)/server.py
gateway-billing-test:
	@python3 -IB tools/mac_job.py $(BILLING_PY) tests/gateway-billing.py
gateway-billing-pin gateway-billing-observe:
	@UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never $(BILLING_PY) $(BILLING)/prepare.py $(@:gateway-billing-%=%)
