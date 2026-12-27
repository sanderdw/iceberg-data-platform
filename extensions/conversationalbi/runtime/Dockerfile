# The CopilotKit runtime: internal network only, no credentials, no telemetry. Context: extensions/conversationalbi/runtime.
FROM node:26.15.1-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS deps
WORKDIR /runtime
COPY package.json package-lock.json ./
# The npm cache stays outside the image.
RUN --mount=type=cache,target=/root/.npm \
    SCARF_ANALYTICS=false npm ci --ignore-scripts --omit=dev --no-audit --no-fund

FROM node:26.15.1-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e
# The runtime only runs node: npm and npx are needed for the install above, not here.
RUN rm -r /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx
WORKDIR /runtime
COPY --from=deps /runtime/node_modules ./node_modules
COPY package.json server.mjs ./
# The image's node user, by number so Kubernetes can verify runAsNonRoot.
USER 1000:1000
ENV NODE_ENV=production COPILOTKIT_TELEMETRY_DISABLED=true DO_NOT_TRACK=1 SCARF_ANALYTICS=false PORT=4000
EXPOSE 4000
CMD ["node", "server.mjs"]
