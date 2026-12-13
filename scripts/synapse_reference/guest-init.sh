#!/bin/sh
set -eu
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
mount -t sysfs sysfs /sys
while read -r module; do insmod "$module"; done < /modules.lst
mount -t 9p -o trans=virtio,version=9p2000.L,ro lab /lab
chmod 1777 /tmp
export PATH=/lab/bin:/lab/otp/bin:/bin:/usr/bin
export LD_LIBRARY_PATH=/lab/libs
export LC_ALL=C.UTF-8
export ERL_FLAGS='-no_dot_erlang +fnu +S 2:2 +SDcpu 1 +SDio 1 +A 2'
mkdir -p /usr/share/postgresql /usr/lib/postgresql
ln -s /lab/pgsql /usr/lib/postgresql/18
ln -s /lab/pgsql/share /usr/share/postgresql/18
for part in $(cat /proc/cmdline); do
    case "$part" in
        alchemy.role=*) role=${part#*=} ;;
        alchemy.node=*) node=${part#*=} ;;
        alchemy.delay=*) delay=${part#*=} ;;
    esac
done

ip link set lo up
mount -t 9p -o trans=virtio,version=9p2000.L,ro identity /identity
ip addr add "10.87.0.$node/24" dev eth0
ip link set eth0 up

if [ "$role" = database ]; then
    mount -t ext4 /dev/vda /pgdata
    mkdir -p /pgdata/data /run/pg
    chmod 0700 /pgdata/data /run/pg
    chown 1000:1000 /pgdata/data /run/pg
    setpriv --reuid=1000 --regid=1000 --clear-groups /lab/pgsql/bin/initdb \
        -D /pgdata/data -L /lab/pgsql/share --auth-local=trust --auth-host=reject \
        --no-locale --encoding=UTF8 -U alchemy_test_admin
    cat > /pgdata/data/pg_hba.conf <<'RULES'
local all alchemy_test_admin peer map=lab_admin
local all synapse_worker peer map=lab_worker
RULES
    cat > /pgdata/data/pg_ident.conf <<'MAPS'
lab_admin root alchemy_test_admin
lab_worker lab synapse_worker
MAPS
    setpriv --reuid=1000 --regid=1000 --clear-groups /lab/pgsql/bin/postgres \
        -D /pgdata/data -c listen_addresses= -c unix_socket_directories=/run/pg \
        -c max_wal_size=128MB -c shared_buffers=128MB -c jit=off &
    while ! /lab/pgsql/bin/pg_isready -h /run/pg -U alchemy_test_admin -d postgres -q; do sleep 0.1; done
    transport="UNIX-CONNECT:/run/pg/.s.PGSQL.5432"
    mkdir -p /run/identity
    cp /identity/* /run/identity/
    chown 1000:1000 /run/identity/*
    proxy_options="fork,reuseaddr,cert=/run/identity/peer.crt,key=/run/identity/peer.key,cafile=/run/identity/ca.crt,verify=1"
    setpriv --reuid=1000 --regid=1000 --clear-groups socat \
        "OPENSSL-LISTEN:4243,bind=10.87.0.10,$proxy_options,commonname=alchemy-worker" "$transport" &
    socat "OPENSSL-LISTEN:4244,bind=10.87.0.10,$proxy_options,commonname=alchemy-observer" "$transport" &
    for port in 1093 1094; do
        while ! grep -Eq ":$port +00000000:0000 +0A" /proc/net/tcp; do sleep 0.1; done
    done
    printf 'alchemy database ready\n'
    wait
else
    ping -n -W1 -c1 10.87.0.10 >/dev/null
    mkdir /run/synapse
    chown 1000:1000 /run/synapse
    chmod 0700 /run/synapse
    proxy="OPENSSL:10.87.0.10:4243,cert=/identity/peer.crt,key=/identity/peer.key,cafile=/identity/ca.crt,verify=1,commonname=alchemy-database"
    socat UNIX-LISTEN:/run/synapse/.s.PGSQL.5432,fork,mode=0600,user=lab "$proxy" &
    while ! /lab/pgsql/bin/pg_isready -h /run/synapse -U synapse_worker -d postgres -q; do sleep 0.1; done
    mkfifo /run/control
    exec 3<>/run/control
    setpriv --reuid=1000 --regid=1000 --clear-groups /lab/synapse worker --slots 8 \
        /run/synapse scheduler_rehearsal actor --scheduler-fixture inventory_scheduler_sample <&3 &
    worker=$!
    (
        sleep "$delay"
        ping -n -W1 -c24 -i0.25 10.87.0.10
        printf 'alchemy network calibrated\n'
    ) &
    while [ -f "/proc/$worker/status" ]; do
        grep VmHWM "/proc/$worker/status" || true
        sleep 2
    done
    wait "$worker"
fi
