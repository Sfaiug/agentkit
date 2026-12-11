# agentkit

You talk. It ships.

```bash
bash -c 's=sudo; [ "$(id -u)" = 0 ] && s=; (command -v git >/dev/null || ($s apt-get update && $s apt-get install -y git) || { printf "%s\n" "ak could not install git; if this account cannot use sudo, get both with the root password:" "  su -l -c \"apt-get update && apt-get install -y git sudo && id -unz +$(id -u) | xargs -0 usermod -aG sudo\"" "then log out and in again, and paste this line again" >&2; exit 1; }) && git clone https://github.com/Sfaiug/agentkit ~/agentkit && git -C ~/agentkit reset -q --hard origin/live && ~/agentkit/install.sh'
```

Type `ak`, press `n` and say what you want. It asks until the goal is clear, works until the change is live or it truly needs you, then tells you once.

[What it is for](AGENTS.md#what-ak-is-for)
