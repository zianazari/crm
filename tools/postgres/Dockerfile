# PostgreSQL with pgvector, on the same Alpine (musl) base as before so existing data
# directories and text indexes stay valid. Built without -march=native (portable to any
# x86-64/arm64 host) and without LLVM bitcode (JIT is not needed for vector search).
FROM postgres:17-alpine

ARG PGVECTOR_VERSION=0.8.0
RUN apk add --no-cache --virtual .build-deps git build-base \
 && git clone --branch "v${PGVECTOR_VERSION}" --depth 1 https://github.com/pgvector/pgvector /tmp/pgvector \
 && make -C /tmp/pgvector OPTFLAGS="" with_llvm=no \
 && make -C /tmp/pgvector OPTFLAGS="" with_llvm=no install \
 && rm -rf /tmp/pgvector \
 && apk del .build-deps
