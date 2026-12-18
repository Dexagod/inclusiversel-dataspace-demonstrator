PY := uv run --python 3.12
# Only the seeder's secret, not the whole .env: its CATALOG_URL/VOCHUB_URL may point at host.docker.internal.
SECRET = SEEDER_CLIENT_SECRET="$$(sed -n 's/^SEEDER_CLIENT_SECRET=//p' ../dataspace/.env 2>/dev/null)"
TESTED := iedereenoveral pictoaccess be-transit osm toerismevlaanderen documents

.PHONY: up down test register knowledge full public e2e

up:            ## start the source proxies (the data space must be up: make -C ../dataspace up)
	docker compose up --build -d --wait

down:
	docker compose down

test:          ## offline unit tests of the proxies
	@for c in $(TESTED); do echo "== $$c"; (cd $$c && $(PY) --with-requirements requirements.txt --with pytest pytest -q) || exit 1; done
	@echo "== seeder token and seeding"; $(PY) --with httpx --with pyyaml --with pytest pytest -q tests/test_token.py tests/test_seed_knowledge.py

register:      ## register every */registration.json in the catalog over HTTP
	@$(SECRET) $(PY) --with httpx --with pyyaml python seed.py register

knowledge:     ## ingest domain-knowledge.yaml into the vocabulary hub over HTTP (needs internet)
	$(PY) --with httpx --with pyyaml python seed.py knowledge

full:          ## everything: all data sources and all documents (local use, closed demos)
	@$(SECRET) $(PY) --with httpx --with pyyaml python seed.py full

public:        ## only what may be published: no private sources, no licence-restricted documents (removes them if present)
	@$(SECRET) $(PY) --with httpx --with pyyaml python seed.py public

e2e:           ## data space + sources end to end (after up and register)
	@$(SECRET) $(PY) --with "mcp>=2.3,<3" --with httpx python tests/e2e.py
