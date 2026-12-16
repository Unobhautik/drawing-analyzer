FROM ubuntu:24.04

# Ubuntu 24.04 ships Python 3.12. DejaVu is used to redraw DXF text into the
# preview PDF (it has Ø and ±), libgomp is needed by onnxruntime.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates fonts-dejavu-core libgomp1 \
 && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /venv
ENV PATH=/venv/bin:$PATH

WORKDIR /app
COPY backend/requirements.txt backend/requirements-dev.txt ./
# rapidocr pulls in the full opencv-python, which wants X11 libs. Swap it for
# the headless build so both packages share one cv2.
RUN pip install --no-cache-dir -r requirements-dev.txt \
 && pip uninstall -y opencv-python \
 && pip install --no-cache-dir --force-reinstall --no-deps "$(grep opencv-python-headless requirements.txt)"

COPY backend/ ./
# samples are used by the accuracy tests and as demo files
COPY samples/ /samples/

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    LLM_CACHE_DIR=/data/llm_cache

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
