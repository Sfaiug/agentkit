#!/bin/sh

# A partial download must not execute even a partial function name.
{
die() { printf '%s\n' "$1" >&2; exit 1; }
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }
# One shell word, quoted only when it needs to be.
quote() {
    case $1 in ''|*[!A-Za-z0-9_@:,./-]*) ;; *) printf '%s' "$1"; return ;; esac
    rest=$1 out=
    while case $rest in *\'*) ;; *) false ;; esac; do out=$out${rest%%\'*}\'\\\'\' rest=${rest#*\'}; done
    printf "'%s'" "$out$rest"
}

ensure_git() {
    case $(uname -s) in
        Darwin)
            git_path=$(command -v git 2>/dev/null || true)
            if [ -z "$git_path" ] || { [ "$git_path" = /usr/bin/git ] && ! xcode-select -p >/dev/null 2>&1; }; then
                die 'Run xcode-select --install to install Git, then try again.'
            fi ;;
        Linux)
            command -v git >/dev/null 2>&1 && return 0
            # Stock Arch and openSUSE leave %wheel off, a minimal openSUSE has no wheel group, and
            # openSUSE's targetpw asks root's password: root turns wheel on where no policy, file
            # or link, is. /bin/sh decides that, as root's login shell may be fish, which lacks { }.
            wheel=' && /bin/sh -c "[ -e /etc/sudoers.d/wheel ] || [ -L /etc/sudoers.d/wheel ] || printf \"%s\n\" \"Defaults:%wheel !targetpw\" \"%wheel ALL=(ALL:ALL) ALL\" | install -m 0440 -T /dev/stdin /etc/sudoers.d/wheel"'
            sudo=sudo up= group=wheel on=
            if [ "$(id -u)" = 0 ]; then sudo=; fi
            if command -v apt-get >/dev/null 2>&1; then up='apt-get update' get='apt-get install -y' group=sudo
            elif command -v dnf >/dev/null 2>&1; then get='dnf install -y'
            elif command -v pacman >/dev/null 2>&1; then get='pacman -Syu --noconfirm --needed' on=$wheel
            elif command -v zypper >/dev/null 2>&1; then get='zypper --non-interactive install' on=$wheel
            else die 'Install Git, then try again.'
            fi
            # sudo runs each package command itself: a sudoers rule may allow just those.
            if [ -z "$sudo" ] || command -v sudo >/dev/null 2>&1; then
                { [ -z "$up" ] || $sudo $up; } && $sudo $get git && return 0
                [ -n "$sudo" ] || die 'Could not install Git.'
            fi
            die "Git is missing and sudo cannot install it. With root's password, run:
  su -l -c $(quote "${up:+$up && }$get sudo git && ${on:+groupadd -f wheel && }usermod -aG $group -- $(quote "$(id -un)")$on")
then log out and in again, and run:
  curl -fsSL https://agorsy.com/install | sh" ;;
    esac
}

clone_one() {
    start=HEAD branch=${AK_REF-}
    if [ -z "${AK_REF+set}" ]; then
        heads=$(git ls-remote --heads -- "$1" refs/heads/live refs/heads/main) || return 1
        if printf '%s\n' "$heads" | grep -q '[[:space:]]refs/heads/live$'; then start=refs/remotes/origin/live branch=live; fi
        if printf '%s\n' "$heads" | grep -q '[[:space:]]refs/heads/main$'; then branch=main; fi
        [ -n "$branch" ] || return 1
    fi
    absent "$2" || die "Already exists: $2"
    # Give the clone its name only once the download is whole and the index is at live.
    parent=${2%/*}/
    mkdir -p "$parent" && part=$(mktemp -d "${parent}agentkit.XXXXXX") || return 1
    # Move into the parent so mv cannot nest our clone in one that finished first.
    checkout=$part/${2##*/}
    # ak updates only a checkout on main (update.py's left_as_is), so a fresh one is main at live.
    git clone --no-checkout -o origin --branch "$branch" -- "$1" "$checkout" &&
        { [ "$branch" != live ] || [ "$start" = HEAD ] || git -C "$checkout" branch -m main; } &&
        git -C "$checkout" reset -q "$start" &&
        mkdir "$checkout/.git/ak-checkout" &&
        mv -n "$checkout" "$parent" && rmdir "$part" && return 0
    rm -rf "$part"
    return 1
}

# Git's gitdir includes apply at the final path. Move only whole entries into place so
# a retry can fill in what is missing without overwriting work, even after a lost hook.
finish_checkout() (
    cd "$1"
    files=$(mktemp -d .git/ak-files.XXXXXX)
    trap 'rm -rf "$files"' EXIT
    git checkout-index --all --prefix="$files/"
    for file in "$files"/* "$files"/.[!.]* "$files"/..?*; do
        if ! absent "$file" && absent "./${file##*/}"; then mv -n "$file" .; fi
    done
    head=$(git rev-parse HEAD)
    git hook run --ignore-missing post-checkout -- "$(printf '%0*d' "${#head}" 0)" "$head" 1
    rmdir .git/ak-checkout
)

main() {
    set -eu
    unset CDPATH GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR
    dir=${AK_INSTALL_DIR-"$HOME/agentkit"}
    tty=${AK_TTY-/dev/tty}
    while [ "$dir" != / ] && [ "${dir%/}" != "$dir" ]; do dir=${dir%/}; done
    case $dir in ''|/|.|..|*/.|*/..|*'
'*) die 'Invalid install directory.' ;; /*) ;; *) dir=./$dir ;; esac
    url=${AK_REPO_URL-https://agorsy.com/agentkit.git}
    fallback=${AK_FALLBACK_REPO_URL-}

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
    if [ -d "$dir/.git/ak-checkout" ]; then
        finish_checkout "$dir"
    fi
    inst=$dir/install.sh
    [ -f "$inst" ] && [ -x "$inst" ] || die "Missing executable: $inst"
    if ! [ -t 0 ] && [ -n "$tty" ] && (exec < "$tty") 2>/dev/null; then
        exec "$inst" "$@" < "$tty"
    fi
    exec "$inst" "$@"
}
}
{ main "$@"; }
