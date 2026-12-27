# Issue log shortcuts, shared by every project. Change them in the issue-logger folder, not here.
ISSUES_PYTHON ?= python3
ISSUES := $(ISSUES_PYTHON) scripts/issues.py

.PHONY: issues issues-find issues-since issues-pending issues-quality issues-collect issues-check
issues:         ## what is open
	@$(ISSUES)
issues-find:    ## search all history: make issues-find FIND=login
	@$(ISSUES) --find "$(FIND)"
issues-since:   ## recent activity: make issues-since DATE=2026-12-27
	@$(ISSUES) --since "$(DATE)"
issues-pending: ## findings not in the log yet
	@$(ISSUES) --pending
issues-quality: ## findings by the AI tool that made the work
	@$(ISSUES) --quality
issues-collect: ## add waiting findings to the log, on a branch from main
	@$(ISSUES) --collect
issues-check:   ## check the log and the shared files
	@$(ISSUES) --check
	@$(ISSUES_PYTHON) scripts/test_issues.py
