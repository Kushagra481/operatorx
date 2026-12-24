import type { OperatorClient } from "./client";
import type { OperatorEvent, VoiceMode, VoiceProvider } from "./types";

/** One way of capturing speech and playing replies. The server decides what is said and heard. */
export interface VoiceIo {
  start(): Promise<void>;
  /** Push-to-talk: open or close the microphone. */
  hold(open: boolean): void;
  stop(): void;
}

export function createVoice(
  provider: VoiceProvider, mode: VoiceMode, client: OperatorClient, onError: (message: string) => void,
): VoiceIo {
  return provider === "browser" ? new BrowserSpeech(mode, client, onError) : new AudioStream(mode, client);
}

// -- speech recognised and spoken by the web browser ---------------------------------------------

/** The part of the Web Speech API used here; TypeScript's DOM library does not include it. */
interface Recognition extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: { resultIndex: number; results: ArrayLike<RecognitionResult> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionResult = ArrayLike<{ transcript: string }> & { isFinal: boolean };
type RecognitionClass = new () => Recognition;

function recognitionClass(): RecognitionClass | undefined {
  const scope = window as { SpeechRecognition?: RecognitionClass; webkitSpeechRecognition?: RecognitionClass };
  return scope.SpeechRecognition ?? scope.webkitSpeechRecognition;
}

const DENIED = "Microphone access was denied. Allow it in the browser's site settings.";
const FATAL: Record<string, string> = {
  "not-allowed": DENIED,
  "service-not-allowed": DENIED,
  "audio-capture": "No microphone was found.",
  "network": "The browser's speech service could not be reached. You can still type.",
};

class BrowserSpeech implements VoiceIo {
  private recognition: Recognition | null = null;
  private listening = false;
  private unsubscribe = () => {};
  private readonly prefix = crypto.randomUUID().slice(0, 8);
  private round = 0;

  constructor(
    private readonly mode: VoiceMode,
    private readonly client: OperatorClient,
    private readonly onError: (message: string) => void,
  ) {}

  async start() {
    const Class = recognitionClass();
    if (!Class) throw new Error("This browser has no speech recognition. Use Chrome or Edge, or type instead.");
    const recognition = new Class();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = navigator.language;
    recognition.onresult = ({ resultIndex, results }) => {
      for (let index = resultIndex; index < results.length; index++) {
        const result = results[index];
        const text = result?.[0]?.transcript.trim();
        if (!result || !text) continue;
        const utterance_id = `${this.prefix}-${this.round}-${index}`;
        this.client.send({ type: "voice.transcript", text, final: result.isFinal, utterance_id });
      }
    };
    recognition.onerror = ({ error }) => {
      const message = FATAL[error];
      if (!message) return; // "no-speech" and "aborted" are part of normal listening.
      this.listening = false;
      this.onError(message);
    };
    // Browsers end recognition after a pause; carry on until the user turns it off.
    recognition.onend = () => {
      if (this.listening) this.listen();
    };
    this.recognition = recognition;
    this.unsubscribe = this.client.onLive((event) => this.play(event));
    if (this.mode === "continuous") this.hold(true);
  }

  private listen() {
    this.round += 1;
    try {
      this.recognition?.start();
    } catch (error) {
      // Already running: a quick release and press can overlap.
      if (!(error instanceof DOMException && error.name === "InvalidStateError")) throw error;
    }
  }

  hold(open: boolean) {
    if (open === this.listening) return;
    this.listening = open;
    if (open) this.listen();
    else this.recognition?.stop(); // Still delivers the final transcript.
  }

  private play(event: OperatorEvent) {
    if (event.type === "voice.interrupted") speechSynthesis.cancel();
    if (event.type !== "voice.output.started") return;
    const { utterance_id, text } = event.payload;
    const speech = new SpeechSynthesisUtterance(text);
    speech.onend = speech.onerror = () => this.client.send({ type: "voice.output_done", utterance_id });
    speechSynthesis.speak(speech);
  }

  stop() {
    this.listening = false;
    this.unsubscribe();
    this.recognition?.abort();
    speechSynthesis.cancel();
  }
}

// -- raw audio for server-side speech models -----------------------------------------------------

const SAMPLE_RATE = 24_000;

class AudioStream implements VoiceIo {
  private context: AudioContext | null = null;
  private microphone: MediaStream | null = null;
  private open: boolean;
  private unsubscribe = () => {};
  private playing = new Set<AudioBufferSourceNode>();
  private playUntil = 0;

  constructor(private readonly mode: VoiceMode, private readonly client: OperatorClient) {
    this.open = mode === "continuous";
  }

  async start() {
    this.microphone = await navigator.mediaDevices
      .getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } })
      .catch(() => {
        throw new Error(DENIED);
      });
    const context = new AudioContext({ sampleRate: SAMPLE_RATE });
    this.context = context;
    await context.audioWorklet.addModule("/pcm-capture.js");
    const capture = new AudioWorkletNode(context, "pcm-capture", { numberOfOutputs: 0 });
    capture.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
      if (this.open) this.client.sendAudio(data);
    };
    context.createMediaStreamSource(this.microphone).connect(capture);
    this.unsubscribe = this.client.onLive((event) => this.play(event));
  }

  hold(open: boolean) {
    if (open === this.open) return;
    this.open = open;
    if (!open && this.mode === "push_to_talk") this.client.send({ type: "voice.end_turn" });
  }

  private play(event: OperatorEvent) {
    if (event.type === "voice.interrupted") this.silence();
    if (event.type !== "voice.output.audio" || !this.context) return;
    const bytes = Uint8Array.from(atob(event.payload.pcm16), (char) => char.charCodeAt(0));
    const samples = new Int16Array(bytes.buffer, 0, bytes.length >> 1);
    if (!samples.length) return;
    const buffer = this.context.createBuffer(1, samples.length, SAMPLE_RATE);
    buffer.copyToChannel(Float32Array.from(samples, (sample) => sample / 32768), 0);
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.context.destination);
    source.onended = () => this.playing.delete(source);
    this.playUntil = Math.max(this.playUntil, this.context.currentTime + 0.02);
    source.start(this.playUntil);
    this.playUntil += buffer.duration;
    this.playing.add(source);
  }

  private silence() {
    this.playing.forEach((source) => source.stop());
    this.playing.clear();
    this.playUntil = 0;
  }

  stop() {
    this.unsubscribe();
    this.silence();
    this.microphone?.getTracks().forEach((track) => track.stop());
    void this.context?.close();
  }
}
