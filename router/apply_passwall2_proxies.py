import argparse
import json
import os
import shlex
import time
from pathlib import Path
import paramiko


def apply_plan(plan_path: Path, host: str, username: str, password: str, exclude_rules: set[str]):
    """Apply 1-to-1 HTTP proxy nodes and per-MAC PassWall2 ACL rules without affecting unrelated farm devices."""
    devices = json.loads(plan_path.read_text(encoding="utf-8"))
    own_rules = {d["rule"] for d in devices}
    target_macs = {d["mac"].upper() for d in devices}

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(host, username=username, password=password, look_for_keys=False, allow_agent=False, timeout=15)

    def run(cmd):
        _, o, e = ssh.exec_command(cmd)
        rc = o.channel.recv_exit_status()
        return rc, o.read().decode("utf-8", errors="ignore"), e.read().decode("utf-8", errors="ignore")

    _, raw_acl, _ = run("uci show passwall2 | grep -E '^passwall2\\.[^@].*(=acl_rule|\\.(sources|enabled|remarks)=)'")
    acl_info = {}
    for line in raw_acl.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        parts = k.split(".")
        sec = parts[1]
        acl_info.setdefault(sec, {})
        if len(parts) == 2 and v.strip() == "acl_rule":
            acl_info[sec]["_is_acl"] = True
        elif len(parts) == 3:
            acl_info[sec][parts[2]] = v.strip()

    cmds = []
    for sec, info in acl_info.items():
        if not info.get("_is_acl") or sec in own_rules or sec in exclude_rules:
            continue
        raw_src = info.get("sources", "")
        try:
            tokens = shlex.split(raw_src)
        except Exception:
            tokens = [t.strip("'") for t in raw_src.split() if t.strip("'")]
        matching = [t for t in tokens if t.upper() in target_macs]
        remaining = [t for t in tokens if t.upper() not in target_macs]
        if matching:
            for m in matching:
                cmds.append(f"uci del_list passwall2.{sec}.sources={shlex.quote(m)}")
            if not remaining:
                cmds.append(f"uci set passwall2.{sec}.enabled='0'")

    for erule in sorted(exclude_rules):
        cmds.append(f"uci -q set passwall2.{erule}.enabled='0' || true")

    for d in devices:
        ip, port, user, pwd = d["proxy"].split(":")
        node, rule, mac = d["node"], d["rule"], d["mac"].upper()
        node_remark = f"{d['name']} | {ip}"
        rule_remark = f"Local PC | {d['name']} | {ip}"
        cmds.extend([
            f"uci set passwall2.{node}=nodes",
            f"uci set passwall2.{node}.type='sing-box'",
            f"uci set passwall2.{node}.remarks={shlex.quote(node_remark)}",
            f"uci set passwall2.{node}.protocol='http'",
            f"uci set passwall2.{node}.address={shlex.quote(ip)}",
            f"uci set passwall2.{node}.port={shlex.quote(port)}",
            f"uci set passwall2.{node}.username={shlex.quote(user)}",
            f"uci set passwall2.{node}.password={shlex.quote(pwd)}",
            f"uci set passwall2.{node}.tls='0'",
            f"uci set passwall2.{rule}=acl_rule",
            f"uci set passwall2.{rule}.enabled='1'",
            f"uci set passwall2.{rule}.mode='1'",
            f"uci set passwall2.{rule}.tcp_redir_ports='1:65535'",
            f"uci set passwall2.{rule}.udp_redir_ports='1:65535'",
            f"uci set passwall2.{rule}.direct_dns_query_strategy='UseIPv4'",
            f"uci set passwall2.{rule}.remote_dns_protocol='tcp'",
            f"uci set passwall2.{rule}.remote_dns='1.1.1.1'",
            f"uci set passwall2.{rule}.remote_dns_detour='remote'",
            f"uci set passwall2.{rule}.remote_fakedns='0'",
            f"uci set passwall2.{rule}.remote_dns_query_strategy='UseIPv4'",
            f"uci set passwall2.{rule}.remote_rewrite_ttl='30'",
            f"uci set passwall2.{rule}.dns_hosts_mode='default'",
            f"uci set passwall2.{rule}.remarks={shlex.quote(rule_remark)}",
            f"uci set passwall2.{rule}.node={shlex.quote(node)}",
            f"uci -q delete passwall2.{rule}.sources || true",
            f"uci add_list passwall2.{rule}.sources={shlex.quote(mac)}",
        ])

    cmds.append("uci commit passwall2")
    stdin, stdout, stderr = ssh.exec_command("sh -s")
    stdin.write("\n".join(cmds) + "\n")
    stdin.flush()
    stdin.channel.shutdown_write()
    rc = stdout.channel.recv_exit_status()
    if rc != 0:
        raise RuntimeError(f"UCI batch failed ({rc}): {stderr.read().decode('utf-8', errors='ignore')}")

    run("/etc/init.d/passwall2 restart")
    time.sleep(4)
    _, ps_out, _ = run("ps | grep -E '/tmp/etc/passwall2/bin/sing-box' | grep -v grep | wc -l")
    print("PassWall2 restarted; active sing-box instances:", ps_out.strip())
    ssh.close()


def main():
    ap = argparse.ArgumentParser(description="Apply per-MAC PassWall2 HTTP proxies on OpenWrt router.")
    ap.add_argument("--plan", required=True, help="JSON list of {name, mac, rule, node, proxy}")
    ap.add_argument("--host", default=os.environ.get("ROUTER_HOST", ""), help="OpenWrt router IP (or ROUTER_HOST env var)")
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", default=os.environ.get("ROUTER_PASSWORD", ""))
    ap.add_argument("--exclude-rules", nargs="*", default=[], help="ACL rule IDs to disable (e.g. excluded slots)")
    args = ap.parse_args()
    if not args.host:
        raise RuntimeError("Missing --host or ROUTER_HOST env var")
    if not args.password:
        raise RuntimeError("Missing --password or ROUTER_PASSWORD env var")
    apply_plan(Path(args.plan), args.host, args.user, args.password, set(args.exclude_rules))


if __name__ == "__main__":
    main()
