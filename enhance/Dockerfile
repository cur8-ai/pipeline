# cur8-enhance: enhancement, quality scores and faces for Cur8 Step 5 (NVIDIA GPU), 0.14.0 (#11).
# CUDA 12.8 / PyTorch 2.7+ so Blackwell cards (RTX 50xx, e.g. the 5060 Ti) are supported.
FROM pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime

LABEL org.opencontainers.image.title="cur8-enhance" \
      org.opencontainers.image.source="https://github.com/cur8-ai/pipeline" \
      org.opencontainers.image.description="GPU helper for Cur8 Step 5 (Real-ESRGAN, GFPGAN, MUSIQ/TOPIQ, ArcFace)" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# insightface builds a small C extension
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "spandrel>=0.4" "pyiqa>=0.1.13" "insightface>=0.7.3" "onnxruntime-gpu>=1.20" \
      "opencv-python-headless>=4.8" "numpy<2.3" "Pillow>=10"

WORKDIR /app
COPY server.py ./

ENV MODELS=/models \
    HF_HOME=/models/hf \
    TORCH_HOME=/models/torch \
    INSIGHTFACE_HOME=/models/insightface \
    PORT=8040 \
    PYTHONUNBUFFERED=1

EXPOSE 8040
CMD ["python", "server.py"]
