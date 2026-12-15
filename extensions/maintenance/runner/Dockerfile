# The isolated run image: one static Go binary on iceberg-go. Built with context extensions/maintenance/runner.
# Each run reaches only the platform's catalog and storage, on an internal network.
FROM golang:1.27.5-trixie@sha256:0927a69e8e51ee2a7c8a9eebd81faf0dc9b363f3192a7e84f8c9b41635565f3c AS build
WORKDIR /src
ENV CGO_ENABLED=0 GOFLAGS=-trimpath
COPY go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod go mod download
COPY job.go health.go maintain.go main.go remote.go retry.go ./
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    go build -ldflags="-s -w" -o /out/maintenance-runner .

FROM gcr.io/distroless/static-debian13:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5
COPY --from=build /out/maintenance-runner /usr/local/bin/maintenance-runner
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/maintenance-runner"]
