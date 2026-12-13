FROM python:3.15.0-alpine3.24

# ICI packed-AAC HLS adapter (automatically available, no FFmpeg network input).
RUN apk add --no-cache ffmpeg=8.1.4-r0

# Set the working directory
WORKDIR /workspace

# Install lightweight dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt



# Copy the structured application package
COPY app/ ./app/

ARG WISP_VERSION=dev
ARG WISP_COMMIT=unknown

# Forces python to immediately flush logs to stdout so they show in Docker logs
ENV PYTHONUNBUFFERED=1
ENV WISP_VERSION=${WISP_VERSION}
ENV WISP_COMMIT=${WISP_COMMIT}

# Expose the configurable Flask web server port
ENV PORT=9001
EXPOSE 9001

# Execute the main orchestrator module
ENTRYPOINT ["python", "-m", "app.main"]
