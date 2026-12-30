ROBOT_HOST ?= robot@192.168.0.225
ROBOT_DIR ?= /home/robot/robot

.PHONY: test deploy status logs

test:
	uv run pytest -v

deploy:
	./scripts/deploy.sh

status:
	ssh -o BatchMode=yes -o ConnectTimeout=8 $(ROBOT_HOST) "cd $(ROBOT_DIR) && echo 'HEAD:' \$$(git rev-parse --short HEAD) && git status -s && systemctl status robot-web.service --no-pager -n 10"

logs:
	ssh -o BatchMode=yes -o ConnectTimeout=8 $(ROBOT_HOST) "journalctl -u robot-web.service -n 40 --no-pager"
