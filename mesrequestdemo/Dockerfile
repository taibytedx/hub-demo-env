# Restfox (web standalone) built from upstream at a pinned commit, with the demo patch
# applied: a fresh browser auto-opens the file workspace at /app/data/hub-demo.
#
# Stage 1: clone, patch and build the UI + web-standalone server
FROM node:19.8.1-alpine3.17 AS build
RUN apk add --no-cache git

ARG RESTFOX_REPO=https://github.com/flawiddsouza/Restfox.git
ARG RESTFOX_COMMIT=e8e158e8de297a2fec0259169e45e647fb989446

RUN git clone --filter=blob:none "$RESTFOX_REPO" /app \
 && git -C /app checkout --quiet "$RESTFOX_COMMIT"

COPY restfox-patch/ /patches/
# .gitattributes keeps *.patch at LF; --ignore-whitespace also tolerates CRLF patches
# from clones made before that (git for Windows with core.autocrlf=true).
RUN cd /app && \
    for p in /patches/*.patch; do \
        [ -e "$p" ] || continue; \
        echo "Applying $p..."; \
        git apply --ignore-whitespace --verbose "$p" || exit 1; \
    done

WORKDIR /app/packages/ui
RUN npm ci && npm run build-web-standalone

WORKDIR /app/packages/web-standalone
RUN npm ci --omit=dev

# Stage 2: runtime
FROM node:19.8.1-alpine3.17
WORKDIR /app/web-standalone
COPY --from=build /app/packages/web-standalone /app/web-standalone
COPY --from=build /app/packages/ui/dist /app/web-standalone/public
VOLUME /app/data
EXPOSE 4004
CMD ["npm", "start"]
