# 统一后端：常用动作
#
#   make setup    建虚拟环境、装依赖、起本地 PG
#   make db       建开发库 + 灌打印站表结构 + 迁移
#   make import   导入真实数据（知识点/先修/题库）
#   make test     全部单测
#   make serve    启动接口服务（开发身份）
#   make doctor   上线前自检

PG_BIN := .runtime/pg/dist/bin
PG_DATA := .runtime/pg/data
PG_PORT := 55432
DSN ?= postgresql://postgres@127.0.0.1:$(PG_PORT)/siyue_unify_dev
DIAG := /Users/a1/Desktop/项目/中小学数学知识图谱诊断项目
EDU := /Users/a1/WorkBuddy/2026-12-02-18-16-52/教研系统原型

export SIYUE_DSN := $(DSN)

.PHONY: setup pg db import test serve doctor clean export

setup:
	python3 -m venv .venv
	./.venv/bin/pip -q install -e .
	@echo "虚拟环境就绪。下一步：make pg"

pg:
	@test -d $(PG_DATA) || $(PG_BIN)/initdb -D $(PG_DATA) -U postgres --auth=trust -E UTF8
	@$(PG_BIN)/pg_ctl -D $(PG_DATA) -o "-p $(PG_PORT) -k $(PWD)/.runtime/pg/run -c listen_addresses=127.0.0.1" \
		-l .runtime/pg/pg.log start || true
	@sleep 1 && $(PG_BIN)/pg_isready -h 127.0.0.1 -p $(PG_PORT)

db: pg
	@$(PG_BIN)/psql -h 127.0.0.1 -p $(PG_PORT) -U postgres -lqt | cut -d'|' -f1 | grep -qw siyue_unify_dev \
		|| $(PG_BIN)/createdb -h 127.0.0.1 -p $(PG_PORT) -U postgres siyue_unify_dev
	$(PG_BIN)/psql -h 127.0.0.1 -p $(PG_PORT) -U postgres -d siyue_unify_dev -q -f docs/ref/siyue_prod-schema.sql
	./.venv/bin/python db/migrate.py up

import: db
	./.venv/bin/siyue import topics    --from "$(DIAG)/data/topics.json"
	./.venv/bin/siyue import prereqs   --from "$(DIAG)/data/dependencies.json"
	./.venv/bin/siyue import questions --from "$(DIAG)/data/questions.json"
	./.venv/bin/siyue import realbank  --from "$(EDU)/js"

test:
	cd tests && ../.venv/bin/python -m unittest test_openapi test_api test_owner test_roster test_ingest test_serve -v

browser:
	python3 tests/browser_adapter.py

serve:
	SIYUE_DEV=1 SIYUE_DEV_TEACHER=1 SIYUE_CORS_ORIGIN='*' ./.venv/bin/siyue serve

doctor:
	./.venv/bin/siyue doctor

export:
	./.venv/bin/siyue export --out backup/$(shell date +%Y%m%d-%H%M)

clean:
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	@echo "缓存已清（数据库与 .runtime 未动）"
