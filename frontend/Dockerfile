# Multi-stage: build the Vite app with the committed lockfile, then serve it with unprivileged nginx on 5182.
# Every base image is pinned by digest (audit SA-17); refresh the digests on a schedule and rebuild with `--pull`.
FROM node:22.23-alpine@sha256:4e5e4d771c83a7427bf92fa7706b43a3bb0e0374ff2583319a4af2e46e05e694 AS build
WORKDIR /app
COPY package.json package-lock.json .npmrc ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# nginx-unprivileged: runs as uid 101 and keeps its pid file and temp dirs under /tmp, so the container needs no root,
# no capabilities and (with a tmpfs on /tmp) no writable root filesystem. It listens on 5182 (any port above 1024).
FROM nginxinc/nginx-unprivileged:1.30-alpine@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03
USER root
# Pick up Alpine security fixes released after the pinned image was built (OpenSSL, libexpat, busybox ...), and drop what
# the site never uses: curl (the HEALTHCHECK uses busybox wget) and the optional nginx modules (none is load_module'd;
# they pull in libxml2, gd and others). The config tree becomes root-owned and read-only to the nginx user.
# The base image pins `nginx=<version>` in /etc/apk/world, which would hold nginx back from the fixed release: unpin it.
RUN apk del --no-cache curl nginx-module-geoip nginx-module-image-filter nginx-module-njs nginx-module-xslt \
    && sed -i 's/^nginx=.*/nginx/' /etc/apk/world \
    && apk upgrade --no-cache \
    && mkdir -p /etc/nginx/snippets \
    && chown -R root:root /etc/nginx \
    && chmod -R go-w /etc/nginx
COPY --chmod=644 nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=644 security-headers.conf /etc/nginx/snippets/security-headers.conf
# Optional real_ip for an outer proxy (P2V2_NGINX_REAL_IP_FROM); the script rewrites the empty default at start-up.
# The snippet is a symlink into /tmp (a tmpfs under compose), because /etc/nginx is read-only for the nginx user.
COPY --chmod=755 docker/40-real-ip.sh /docker-entrypoint.d/40-real-ip.sh
RUN ln -s /tmp/real-ip.conf /etc/nginx/snippets/real-ip.conf
COPY --from=build /app/dist /usr/share/nginx/html
USER 101
EXPOSE 5182
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD wget -q -O /dev/null http://127.0.0.1:5182/ || exit 1
