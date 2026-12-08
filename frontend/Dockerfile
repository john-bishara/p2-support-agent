# Multi-stage: build the Vite app with the committed lockfile, then serve it with nginx on 5182.
FROM node:22.23-alpine AS build
WORKDIR /app
COPY package.json package-lock.json .npmrc ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:1.28-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /etc/nginx/snippets/security-headers.conf
# Optional real_ip for an outer proxy (P2V2_NGINX_REAL_IP_FROM); the script rewrites the empty default at start-up.
COPY --chmod=755 docker/40-real-ip.sh /docker-entrypoint.d/40-real-ip.sh
RUN touch /etc/nginx/snippets/real-ip.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 5182
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD wget -q -O /dev/null http://127.0.0.1:5182/ || exit 1
