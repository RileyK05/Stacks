// Wording for the Settings readout of where search and reranking run
// (GET /settings/encoders; backend common/accelerators.py).

export type GpuStatus = 'verified' | 'unchecked' | 'failed';

export interface GpuInfo {
  device: string;
  runtime: string;
  status: GpuStatus;
  detail?: string;
}

export interface EncoderInfo {
  role: 'search' | 'rerank';
  loaded: boolean;
  device: string;
  runtime: string;
  on_gpu: boolean;
}

export interface EncodersInfo {
  mode: 'auto' | 'gpu' | 'cpu';
  gpu_preference: string;
  gpus: GpuInfo[];
  encoders: EncoderInfo[];
  gpu_stopped: boolean;
}

export type Tone = 'gpu' | 'cpu' | 'warn';

/** "Intel(R) Arc(TM) 140V GPU (16GB)" → "Intel Arc 140V GPU (16GB)". */
export function deviceName(raw: string): string {
  return raw
    .replace(/\((?:R|TM|C)\)|[®™©]/gi, '')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

/** One line on what is happening now, and its tone. */
export function headline(view: EncodersInfo): { tone: Tone; text: string } {
  if (view.mode === 'cpu') {
    return { tone: 'cpu', text: 'Running on the CPU. GPU use is turned off.' };
  }
  if (view.gpu_stopped) {
    return {
      tone: 'warn',
      text: 'The GPU stopped responding, so search runs on the CPU until you restart Stacks.'
    };
  }
  const live = view.encoders.find((encoder) => encoder.loaded && encoder.on_gpu);
  if (live) return { tone: 'gpu', text: `Running on ${deviceName(live.device)}.` };
  const usable = view.gpus.find((gpu) => gpu.status !== 'failed');
  if (usable) {
    return usable.status === 'verified'
      ? { tone: 'gpu', text: `Ready on ${deviceName(usable.device)}. It loads with your next search.` }
      : {
          tone: 'gpu',
          text: `${deviceName(usable.device)} will be checked against the CPU the first time you search.`
        };
  }
  if (view.gpus.length) {
    return {
      tone: 'warn',
      text: `Running on the CPU: ${deviceName(view.gpus[0].device)} did not pass its check.`
    };
  }
  return { tone: 'cpu', text: 'Running on the CPU. No compatible GPU was found.' };
}

export function roleLabel(role: EncoderInfo['role']): string {
  return role === 'search' ? 'Search' : 'Reranking';
}

export function encoderLine(encoder: EncoderInfo): string {
  if (!encoder.loaded) return 'Not loaded. It loads with the next search.';
  return encoder.on_gpu ? `${deviceName(encoder.device)} · ${encoder.runtime}` : 'CPU';
}

export function gpuStatusText(gpu: GpuInfo): string {
  if (gpu.status === 'verified') return 'Checked: gives the same results as the CPU';
  if (gpu.status === 'unchecked') return 'Not checked yet';
  return gpu.detail?.startsWith('output differed')
    ? 'Not used: its results differed from the CPU'
    : 'Not used: it would not start. Stacks tries again in a week or after an update.';
}
