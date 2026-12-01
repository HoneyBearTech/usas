INVENTORY ?= inventory/hosts.yml
PLAYBOOK  := ansible-playbook -i $(INVENTORY)
LIMIT     ?=
ARGS      ?=
LIMIT_ARG := $(if $(LIMIT),--limit $(LIMIT),)
# The cluster inventory (inventory/pve.usas_pve.example.yml), added to the updates targets when it exists.
CLUSTER_INVENTORY ?= $(wildcard inventory/pve.usas_pve.yml)
CLUSTER_ARG := $(if $(CLUSTER_INVENTORY),-i $(CLUSTER_INVENTORY),)

.PHONY: help deps app lint syntax test test-updates test-baseline test-kubernetes repin-centos catalog catalog-check k3s-catalog k3s-catalog-check catalog-test fuzz webui-test webui-browser image smoke webui-vms ui site prepare-node build-installer provision baseline keys updates updates-check kubernetes kubernetes-upgrade

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

deps: ## Install Python deps (including the web UI's) and the Ansible collections at the exact versions requirements.yml pins
	pip install -r requirements.txt -r requirements-dev.txt -r requirements-webui.in
	ansible-galaxy collection install -r requirements.yml --upgrade

app: ## Install the web UI app's packages (npm ci) and build it into webui/usas_web/static/app
	cd webui/frontend && npm ci --ignore-scripts && npm run build

lint: ## Run yamllint, ansible-lint and ruff
	yamllint .
	ansible-lint
	ruff check

syntax: ## Syntax-check every playbook against the example inventory
	ansible-playbook -i inventory/hosts.example.yml --syntax-check playbooks/site.yml playbooks/prepare-node.yml \
	  playbooks/updates.yml playbooks/kubernetes.yml

test: ## Integration tests against containers and a mock Proxmox API (needs Docker; PART=installer, baseline or options runs one part)
	USAS_PART=$(PART) tests/run.sh

test-updates: ## Integration tests of the updates playbook (needs Docker; OS=debian-12, rocky-9, ... picks the release)
	tests/updates.sh

test-baseline: ## The baseline on one OS (needs Docker; OS=debian-12 picks the release, debian-13 by default)
	tests/baseline.sh

test-kubernetes: ## k3s on four containers, three servers and an agent (needs Docker; OS=debian-13 or rocky-9, ubuntu-26.04 by default)
	tests/kubernetes.sh

repin-centos: ## Repin the test image's CentOS Stream digests that quay.io no longer serves (needs Docker)
	tests/repin-centos-stream.sh

catalog: ## Pin the newest image of every supported release in the OS catalog (vendor signatures checked; needs gpgv)
	python3 tools/update_os_catalog.py

catalog-check: ## Check every image the OS catalog pins against the vendors again, and list newer builds
	python3 tools/update_os_catalog.py --check

k3s-catalog: ## Add k3s' newest patch releases and the newest kube-vip images and Helm to the k3s catalog; CHART=<version>|newest moves Argo CD's chart
	python3 tools/update_k3s_catalog.py $(if $(CHART),--chart="$$CHART")

k3s-catalog-check: ## Check every pin in the k3s catalog against upstream again, and list newer releases
	python3 tools/update_k3s_catalog.py --check

catalog-test: ## Unit tests for tools/ and the checks on requirements.yml and scripts/tested-versions.sh, offline (needs gpg; pytest from requirements-dev.txt)
	python3 -m pytest tests/tools -p no:cacheprovider --cov=tools --cov-report=term-missing --cov-fail-under=80

fuzz: ## Atheris fuzz targets, FUZZ_SECONDS each (Linux x86-64; needs requirements-fuzz.txt)
	tests/fuzz/run.sh

webui-test: ## The web UI's unit tests (server and app), with coverage
	cd webui && python -m pytest
	cd webui/frontend && npm run check && npm test

webui-browser: ## The web UI in Chromium: keyboard, focus, live regions, axe-core (after make app and the collections)
	tests/webui-browser.sh

image: ## Build the container image as ubuntu-server-auto-setup:dev
	docker build -t ubuntu-server-auto-setup:dev .

smoke: ## Build the image and smoke-test it against the mock Proxmox API (needs Docker)
	tests/webui-smoke.sh

webui-vms: ## Build the image and test the VMs page's runs against a systemd container (needs Docker)
	tests/webui-vms.sh

ui: app ## Build the app, then run the web UI from this checkout on http://localhost:8080, data in .webui-data/
	USAS_HOST=127.0.0.1 USAS_PROJECT_DIR=$(CURDIR) USAS_DATA_DIR=$(CURDIR)/.webui-data PYTHONPATH=webui python -m usas_web

site: ## Build installer, provision missing VMs, apply baseline
	$(PLAYBOOK) playbooks/site.yml $(LIMIT_ARG) $(ARGS)

prepare-node: ## Optional, once, as root: set up pve_ssh_user on the Proxmox node(s) so the builds need no root
	$(PLAYBOOK) playbooks/prepare-node.yml $(LIMIT_ARG) $(ARGS)

build-installer: ## Download and remaster the Ubuntu ISO on the Proxmox nodes the servers use
	$(PLAYBOOK) playbooks/build-installer.yml $(LIMIT_ARG) $(ARGS)

provision: ## Create and auto-install VMs that don't exist yet
	$(PLAYBOOK) playbooks/provision-vms.yml $(LIMIT_ARG) $(ARGS)

baseline: ## Apply the server baseline (users, SSH, UFW, Fail2Ban, updates)
	$(PLAYBOOK) playbooks/baseline.yml $(LIMIT_ARG) $(ARGS)

keys: ## Re-sync GitHub SSH keys only
	$(PLAYBOOK) playbooks/baseline.yml --tags ssh_keys $(LIMIT_ARG) $(ARGS)

kubernetes: ## Build the k3s clusters of the k8s_<cluster>_servers and _agents groups (after the baseline)
	$(PLAYBOOK) playbooks/kubernetes.yml $(LIMIT_ARG) $(ARGS)

kubernetes-upgrade: ## Move the clusters to their k8s_version, one node at a time (servers first, drained, uncordoned)
	$(PLAYBOOK) playbooks/kubernetes.yml --tags upgrade $(LIMIT_ARG) $(ARGS)

updates-check: ## Report the package updates each server would get, changing nothing
	$(PLAYBOOK) $(CLUSTER_ARG) playbooks/updates.yml --check $(LIMIT_ARG) $(ARGS)

updates: ## Install package updates on the servers (reboots only with updates_reboot: if_required)
	$(PLAYBOOK) $(CLUSTER_ARG) playbooks/updates.yml $(LIMIT_ARG) $(ARGS)
