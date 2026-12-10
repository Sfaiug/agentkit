# agentkit

You talk. It ships.

```bash
bash -c 's=sudo; [ "$(id -u)" = 0 ] && s=; (command -v git >/dev/null || ($s apt-get update && $s apt-get install -y git)) && git clone https://github.com/Sfaiug/agentkit ~/agentkit && git -C ~/agentkit reset -q --hard origin/live && ~/agentkit/install.sh'
```

Type `ak`, press `n` and say what you want. It asks until the goal is clear, works until the change is live or it truly needs you, then tells you once.

[What it is for](AGENTS.md#what-ak-is-for)
