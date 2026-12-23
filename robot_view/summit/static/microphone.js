// 音频线程将浏览器的原生采样率（常见 44.1 / 48 kHz）转换成 16 kHz 单声道 PCM16 LE。
// 按输入样本与目标采样窗的重叠长度求均值，跨 process() 保留相位，避免分块取整漂移。
class Microphone extends AudioWorkletProcessor {
  remaining = sampleRate;
  sum = 0;
  offset = 0;

  process(inputs) {
    const samples = inputs[0][0];
    if (!samples) return true;
    for (const value of samples) {
      let weight = 16000;
      while (weight >= this.remaining) {
        const sample = (this.sum + value * this.remaining) / sampleRate;
        weight -= this.remaining;
        this.remaining = sampleRate;
        this.sum = 0;
        if (!this.offset) {
          this.packet = new DataView(new ArrayBuffer(1 + 640 * 2)); // 40 ms
          this.packet.setUint8(0, 65); // A + PCM
          this.offset = 1;
        }
        this.packet.setInt16(this.offset, Math.max(-32768, Math.min(32767, Math.round(sample * 32768))), true);
        this.offset += 2;
        if (this.offset === this.packet.byteLength) {
          this.port.postMessage(this.packet.buffer, [this.packet.buffer]);
          this.offset = 0;
        }
      }
      this.sum += value * weight;
      this.remaining -= weight;
    }
    return true; // 不写输出，麦克风不会直接回放到扬声器
  }
}
registerProcessor('summit-mic', Microphone);
