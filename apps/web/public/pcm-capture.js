// Converts microphone input to 16-bit PCM in 20 ms chunks. The context runs at the target rate.
class PcmCapture extends AudioWorkletProcessor {
  chunk = new Int16Array(480);
  filled = 0;

  process([input]) {
    for (const sample of input?.[0] ?? []) {
      this.chunk[this.filled++] = Math.max(-1, Math.min(1, sample)) * 32767;
      if (this.filled === this.chunk.length) {
        this.port.postMessage(this.chunk.buffer, [this.chunk.buffer]);
        this.chunk = new Int16Array(480);
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("pcm-capture", PcmCapture);
