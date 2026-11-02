# syntax=docker/dockerfile:1
# The Atlas web app: plain static files served by nginx (no build step), running as a non-root user.
FROM nginxinc/nginx-unprivileged:1.27-alpine
# ATLAS_API_UPSTREAM: where this server forwards /v1 (the API's internal address).
# ATLAS_API_URL: leave empty to use that proxy; set it to call a separate API origin directly
#                (that API then needs ATLAS_CORS_ORIGINS set to this site's origin).
ENV ATLAS_API_UPSTREAM=http://api:8000 \
    ATLAS_API_URL="" \
    NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY nginx/ /etc/nginx/templates/
COPY public/ /usr/share/nginx/html/
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD wget -q --spider http://127.0.0.1:8080/index.html || exit 1
