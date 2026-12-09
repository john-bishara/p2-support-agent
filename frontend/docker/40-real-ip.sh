#!/bin/sh
# Writes nginx's real_ip snippet from P2V2_NGINX_REAL_IP_FROM (comma-separated addresses or CIDRs of an OUTER proxy,
# e.g. a load balancer or TLS terminator in front of 5182). Empty or unset: an empty snippet, so nginx trusts no
# X-Forwarded-For and $remote_addr stays the TCP peer. A value that is not an address or CIDR, or a /0 prefix, stops
# the container (fail closed: a typo must not silently trust the wrong peer, or every peer). Run by the nginx image's
# entrypoint (/docker-entrypoint.d) before nginx starts; REAL_IP_SNIPPET overrides the output path (tests).
set -eu
out="${REAL_IP_SNIPPET:-/etc/nginx/snippets/real-ip.conf}"
trusted="${P2V2_NGINX_REAL_IP_FROM:-}"
: > "$out"
[ -z "$trusted" ] && exit 0
for entry in $(printf '%s' "$trusted" | tr ',' ' '); do
    case "$entry" in
        *[!0-9A-Fa-f.:/]*)
            echo "40-real-ip.sh: P2V2_NGINX_REAL_IP_FROM entry is not an address or CIDR: $entry" >&2
            exit 1
            ;;
    esac
    case "$entry" in
        */)
            echo "40-real-ip.sh: P2V2_NGINX_REAL_IP_FROM entry has an empty prefix: $entry" >&2
            exit 1
            ;;
        */*)
            # A /0 prefix (0.0.0.0/0, ::/0, /00) would trust every client's X-Forwarded-For.
            case "${entry##*/}" in
                *[!0]*) ;;
                *)
                    echo "40-real-ip.sh: a /0 prefix trusts every client, refused: $entry" >&2
                    exit 1
                    ;;
            esac
            ;;
    esac
    printf 'set_real_ip_from %s;\n' "$entry" >> "$out"
done
printf 'real_ip_header X-Forwarded-For;\nreal_ip_recursive on;\n' >> "$out"
