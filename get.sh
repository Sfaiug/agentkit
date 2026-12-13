#!/bin/sh

# A partial download must not execute even a partial function name.
{
die() { printf '%s\n' "$1" >&2; exit 1; }
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }

ensure_git() {
    case $(uname -s) in
        Darwin)
            git_path=$(command -v git 2>/dev/null || true)
            if [ -z "$git_path" ] || { [ "$git_path" = /usr/bin/git ] && ! xcode-select -p >/dev/null 2>&1; }; then
                die 'Run xcode-select --install to install Git, then try again.'
            fi ;;
        Linux)
            command -v git >/dev/null 2>&1 && return 0
            sudo=
            if [ "$(id -u)" != 0 ]; then sudo=sudo; fi
            if command -v apt-get >/dev/null 2>&1; then
                $sudo apt-get update && $sudo apt-get install -y git
            elif command -v dnf >/dev/null 2>&1; then
                $sudo dnf install -y git
            elif command -v pacman >/dev/null 2>&1; then
                $sudo pacman -Syu --noconfirm --needed git
            elif command -v zypper >/dev/null 2>&1; then
                $sudo zypper --non-interactive install git
            else
                die 'Install Git, then try again.'
            fi ;;
    esac
}

clone_one() {
    if [ -n "${AK_REF+set}" ]; then
        branch=$AK_REF
    else
        heads=$(git ls-remote --heads -- "$1" refs/heads/live refs/heads/main) || return 1
        if printf '%s\n' "$heads" | grep -q '[[:space:]]refs/heads/live$'; then branch=live
        elif printf '%s\n' "$heads" | grep -q '[[:space:]]refs/heads/main$'; then branch=main
        else return 1
        fi
    fi
    absent "$2" || die "Already exists: $2"
    git clone -o origin --branch "$branch" -- "$1" "$2" && return 0
    absent "$2" || die "Clone failed. Inspect $2 before retrying."
    return 1
}

main() {
    set -eu
    unset CDPATH GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR
    dir=${AK_INSTALL_DIR-"$HOME/agentkit"}
    tty=${AK_TTY-/dev/tty}
    while [ "$dir" != / ] && [ "${dir%/}" != "$dir" ]; do dir=${dir%/}; done
    case $dir in ''|/|.|..|*/.|*/..|*'
'*) die 'Invalid install directory.' ;; esac
    url=${AK_REPO_URL-https://agorsy.com/agentkit.git}
    fallback=
    if [ -z "${AK_REPO_URL+set}" ]; then fallback=https://github.com/Sfaiug/agentkit; fi
    fallback=${AK_FALLBACK_REPO_URL-$fallback}

    fresh=false
    if [ ! -e "$dir/.git" ]; then
        absent "$dir" || die "Already exists: $dir"
        [ -n "$url$fallback" ] || die 'No repository URL supplied.'
        fresh=true
    fi
    ensure_git
    if [ -n "${AK_REF+set}" ]; then
        case $AK_REF in ''|-*) die 'Invalid branch name.' ;; esac
        git check-ref-format "refs/heads/$AK_REF" || die 'Invalid branch name.'
    fi
    if "$fresh" && ! { [ -n "$url" ] && clone_one "$url" "$dir"; }; then
        [ -n "$fallback" ] && absent "$dir" && clone_one "$fallback" "$dir" || die 'Could not clone the repository.'
    fi
    inst=$dir/install.sh
    case $inst in /*) ;; *) inst=./$inst ;; esac
    [ -f "$inst" ] && [ -x "$inst" ] || die "Missing executable: $inst"
    if ! [ -t 0 ] && [ -n "$tty" ] && (exec < "$tty") 2>/dev/null; then
        exec "$inst" "$@" < "$tty"
    fi
    exec "$inst" "$@"
}
}
{ main "$@"; }
