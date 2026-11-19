# Stage 1: Generate Python gRPC stubs from the Envoy external_processor proto
FROM bufbuild/buf AS BUF
RUN apk add git
ARG proto_path="envoy/service/ext_proc/v3/external_processor.proto"
COPY buf.gen.yaml .
RUN buf -v generate https://github.com/envoyproxy/envoy.git#subdir=api \
  --path $proto_path --include-imports

# Stage 2: Python runtime
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=BUF /protodef /app
COPY interceptor.py .
EXPOSE 50051
CMD ["python", "interceptor.py"]
