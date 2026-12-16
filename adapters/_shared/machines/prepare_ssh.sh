#!/bin/sh
# adapters/_shared/machines/prepare_ssh.sh
# Purpose: Sets a Debian or Ubuntu machine up for Haskap without Incus, as root (the Ansible
#   playbook beside it, setup_ssh.yml, runs it): each step runs there in the same bubblewrap
#   sandbox as on the person's own computer, as a user of its own:
#   1. refuses a machine systemd did not boot (a Docker container, such as RunPod's,
#      Vast.ai's or Modal's): a step's memory limit is a systemd user scope, and such a container
#      usually refuses the user namespaces bubblewrap needs too;
#   2. installs what a step's sandbox needs from the distribution: python3, bubblewrap, xvfb, git,
#      CA certificates, and dbus-user-session (the user manager's bus that sets a scope's limit);
#   3. makes the unprivileged user steps run as (no password, no sudo, in no group but its own);
#      a user of that name that already exists is used only when it is unprivileged too;
#   4. lets the person's SSH keys (the public keys their SSH agent holds) log in as that user:
#      kept by root in /etc/ssh/haskap/<user>, which an sshd drop-in (a Match block for that
#      user, checked with sshd -t and sshd -T) names as its only authorized keys, so nothing in
#      the user's own home (which its steps can change) is written by root or trusted by sshd;
#   5. keeps that user's systemd manager running between logins (loginctl enable-linger), so a
#      step's memory and process limit is a scope there.
#   Nothing else is changed (sshd's setting for every other user is checked to be as it
#   was): no sysctl, no AppArmor profile, no sandbox setting is weakened. The ONE exception is
#   opt-in: with APPLIANCES ("1"), given only when the person adds the machine for appliance
#   entries (`machines add --appliances`), the user is added to the `docker` group so an entry
#   whose appliance runs on the machine's own Docker (sandbox.needs "machine-appliance", such as
#   ARTEX) can reach that daemon. Docker-group membership is control of Docker, so root-equivalent
#   on this machine: use it only on a disposable machine you keep for appliances.
# Usage: prepare_ssh.sh STEPS_USER KEYS_BASE64 [APPLIANCES]
# Used by: setup_ssh.yml (ansible.builtin.script).
# Running it again is safe: what is done is left as it is, and the keys are written again.
set -eu

STEPS="$1"; KEYS="$2"; APPLIANCES="${3:-}"
case "$STEPS" in haskap-*) ;; *) echo "not Haskap's user name: $STEPS" >&2; exit 2;; esac
[ "$(id -u)" = 0 ] || { echo "prepare_ssh.sh runs as root" >&2; exit 2; }

pid1="$(cat /proc/1/comm 2>/dev/null || true)"
if [ ! -d /run/systemd/system ]; then
  echo "This machine's first process is ${pid1:-unknown}, not systemd, so it is a container" \
       "(as RunPod, Vast.ai and Modal give), not a machine Haskap can run steps on" >&2
  exit 6
fi

. /etc/os-release
case "$ID" in
  debian|ubuntu) ;;
  *) echo "Haskap sets up Debian or Ubuntu machines; this is $ID" >&2; exit 3 ;;
esac
export DEBIAN_FRONTEND=noninteractive
need=""
for pkg in python3 bubblewrap xvfb ca-certificates git dbus-user-session nftables iproute2; do
  dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "ok installed" || need="$need $pkg"
done
if [ -n "$need" ]; then
  apt-get update -q
  # shellcheck disable=SC2086
  apt-get install -y -q --no-install-recommends $need
fi

if id "$STEPS" >/dev/null 2>&1; then
  [ "$(id -u "$STEPS")" != 0 ] || { echo "$STEPS is root here" >&2; exit 7; }
  for g in $(id -nG "$STEPS"); do
    case "$g" in
      "$STEPS") ;;
      docker) [ -n "$APPLIANCES" ] || { echo "$STEPS is in the group docker here; Haskap's user" \
                "must be in none but its own (unless the machine is added with --appliances)" >&2
              exit 7 ; } ;;
      *) echo "$STEPS is in the group $g here; Haskap's user must be in none but its own" >&2
         exit 7 ;;
    esac
  done
else
  useradd -m -U -s /bin/sh "$STEPS"
fi
passwd -l "$STEPS" >/dev/null
# Opt-in only (--appliances): let the user reach the machine's own Docker, for an entry whose
# appliance runs there (sandbox.needs "machine-appliance"). This is control of Docker, so
# root-equivalent on this machine; it is given only on a machine the person keeps for appliances.
if [ -n "$APPLIANCES" ]; then
  if ! command -v docker >/dev/null 2>&1 || ! getent group docker >/dev/null 2>&1; then
    echo "--appliances needs Docker Engine installed here (its 'docker' group), so an appliance" \
         "entry can run on this machine's own Docker; install it and run this again" >&2
    exit 9
  fi
  usermod -aG docker "$STEPS"
  echo "$STEPS was added to the docker group (--appliances): an appliance entry can use this" \
       "machine's own Docker. This is root-equivalent here; keep this machine for appliances."
fi
# The keys are root's, outside the user's home: sshd reads them for this user alone from
# /etc/ssh/haskap/<user> (a Match block in a drop-in of its own), never from ~/.ssh, which the
# user (and so what its steps run) can change. Root never writes, follows or changes the
# ownership of anything in that home, and a key a step adds there lets no one in.
keys_dir=/etc/ssh/haskap
drop_in=/etc/ssh/sshd_config.d/40-haskap.conf
sshd="$(command -v sshd || echo /usr/sbin/sshd)"
[ -x "$sshd" ] || { echo "this machine has no sshd" >&2; exit 8; }
[ -d /run/sshd ] || install -d -m 0755 -o root -g root /run/sshd
grep -Eqi '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\.d/\*\.conf' \
  /etc/ssh/sshd_config || {
  echo "this machine's /etc/ssh/sshd_config does not include /etc/ssh/sshd_config.d/*.conf," \
       "where Haskap says where its user's keys are" >&2
  exit 8; }
probe="host=haskap.invalid,addr=127.0.0.1,laddr=127.0.0.1,lport=22"
before="$("$sshd" -T -C "user=root,$probe")"
umask 022
install -d -m 0755 -o root -g root "$keys_dir"
printf %s "$KEYS" | base64 -d | grep -E '^(ssh-|ecdsa-|sk-)' > "$keys_dir/.$STEPS.new" \
  || { rm -f "$keys_dir/.$STEPS.new"; echo "no SSH key was given" >&2; exit 2; }
chown root:root "$keys_dir/.$STEPS.new"
chmod 0644 "$keys_dir/.$STEPS.new"
mv -f "$keys_dir/.$STEPS.new" "$keys_dir/$STEPS"
printf '# Haskap (prepare_ssh.sh): its user %s logs in with the keys root keeps for it.\nMatch User %s\n\tAuthorizedKeysFile %s/%%u\n' \
  "$STEPS" "$STEPS" "$keys_dir" > "$drop_in.new"
chmod 0644 "$drop_in.new"
mv -f "$drop_in.new" "$drop_in"
# Checked before sshd is told: the whole configuration is sound, the user's keys are only
# those, and no one else's setting changed (the Match block does not run on past its file).
if ! "$sshd" -t \
   || [ "$("$sshd" -T -C "user=$STEPS,$probe" | grep -i '^authorizedkeysfile ')" \
        != "authorizedkeysfile $keys_dir/%u" ] \
   || [ "$("$sshd" -T -C "user=root,$probe")" != "$before" ]; then
  rm -f "$drop_in"
  echo "sshd did not take Haskap's setting for its user's keys ($drop_in), so it was removed" >&2
  exit 8
fi
for unit in ssh.service sshd.service; do
  systemctl try-reload-or-restart "$unit" 2>/dev/null && break
done || true

loginctl enable-linger "$STEPS"
systemctl start "user@$(id -u "$STEPS").service"
echo "Haskap's user $STEPS is ready"
