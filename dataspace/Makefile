PY := uv run --python 3.12
COMPONENTS := catalog connector vochub

.PHONY: auth-check mcp-token reset-auth calls up up-catalog up-vochub up-connector down check test logs clean

up:            ## start the stack
	@test -f .env || cp .env.example .env
	docker compose up --build -d --wait

up-catalog:    ## only the catalog (broker)
	docker compose up --build -d --wait catalog

up-vochub:     ## only the vocabulary hub and its vector store
	docker compose up --build -d --wait vochub vochub-vectors

up-connector:  ## only the connector, using CATALOG_URL, VOCHUB_URL and SOURCE_URL_MAP from .env
	@test -f .env || cp .env.example .env
	docker compose up --build -d --wait --no-deps connector

down:
	docker compose down

test:          ## unit and contract tests of every component, offline
	@for c in $(COMPONENTS); do echo "== $$c"; (cd $$c && $(PY) --with-requirements requirements.txt --with pytest pytest -q) || exit 1; done

check: test    ## the gate: tests plus a compose build
	docker compose config -q
	docker compose build

calls:         ## summary of the connector's logged tool calls (needs CALL_LOG=1 in .env); SINCE=30m limits it
	docker compose logs --no-log-prefix $(if $(SINCE),--since $(SINCE),) connector | python3 connector/calls.py

logs:
	docker compose logs -f

reset-auth:    ## drop Keycloak's database and re-import auth/realm.json (loses accounts made in its console)
	docker compose stop auth
	docker compose rm -f auth
	docker volume rm accessibility-dataspace_auth-data
	docker compose up -d --wait auth

auth-check:    ## fetch a seeder token and print its main claims (never the token)
	@set -a; . ./.env; set +a; \
	curl -s -d grant_type=client_credentials -d client_id=seeder -d client_secret="$$SEEDER_CLIENT_SECRET" \
	  http://localhost:8080/auth/realms/dataspace/protocol/openid-connect/token | python3 -c "import sys,json,base64; \
	t=json.load(sys.stdin)['access_token'].split('.')[1]; c=json.loads(base64.urlsafe_b64decode(t+'='*(-len(t)%4))); \
	print({k: c.get(k) for k in ('iss','aud','azp','scope')}, c['realm_access']['roles'])"

mcp-token:     ## print a 1-hour Bearer token for the connector, to paste into the MCP Inspector (Authentication, Bearer token)
	@set -a; . ./.env; set +a; \
	curl -sf -d grant_type=client_credentials -d client_id=seeder -d client_secret="$$SEEDER_CLIENT_SECRET" \
	  $${AUTH_URL:-http://localhost:8080/auth}/realms/dataspace/protocol/openid-connect/token \
	  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])"

clean:         ## stop and delete all volumes (catalog registrations and vectors)
	docker compose down -v
