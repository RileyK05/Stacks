import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  deviceName,
  encoderLine,
  gpuStatusText,
  headline,
  type EncoderInfo,
  type EncodersInfo,
  type GpuInfo
} from './encoders';

const arc: GpuInfo = { device: 'Intel(R) Arc(TM) 140V GPU (16GB)', runtime: 'DirectML', status: 'verified' };
const idle: EncoderInfo[] = [
  { role: 'search', loaded: false, device: 'CPU', runtime: 'CPU', on_gpu: false },
  { role: 'rerank', loaded: false, device: 'CPU', runtime: 'CPU', on_gpu: false }
];

function view(overrides: Partial<EncodersInfo>): EncodersInfo {
  return { mode: 'auto', gpu_preference: 'high_performance', gpus: [arc], encoders: idle, gpu_stopped: false, ...overrides };
}

test('device names lose trademark marks', () => {
  assert.equal(deviceName('Intel(R) Arc(TM) 140V GPU (16GB)'), 'Intel Arc 140V GPU (16GB)');
  assert.equal(deviceName('AMD Radeon™ 780M'), 'AMD Radeon 780M');
  assert.equal(deviceName('NVIDIA GeForce RTX 4060 Laptop GPU'), 'NVIDIA GeForce RTX 4060 Laptop GPU');
});

test('the headline says where search runs now, or will', () => {
  const live = view({ encoders: [{ ...idle[0], loaded: true, on_gpu: true, device: arc.device, runtime: 'DirectML' }, idle[1]] });
  assert.deepEqual(headline(live), { tone: 'gpu', text: 'Running on Intel Arc 140V GPU (16GB).' });
  assert.equal(headline(view({})).text, 'Ready on Intel Arc 140V GPU (16GB). It loads with your next search.');
  assert.match(headline(view({ gpus: [{ ...arc, status: 'unchecked' }] })).text, /checked against the CPU the first time/);
  assert.deepEqual(headline(view({ gpus: [] })), { tone: 'cpu', text: 'Running on the CPU. No compatible GPU was found.' });
});

test('a failed or stopped GPU and CPU mode are said plainly', () => {
  assert.deepEqual(headline(view({ gpus: [{ ...arc, status: 'failed' }] })), {
    tone: 'warn',
    text: 'Running on the CPU: Intel Arc 140V GPU (16GB) did not pass its check.'
  });
  assert.equal(headline(view({ gpu_stopped: true })).tone, 'warn');
  assert.equal(headline(view({ mode: 'cpu' })).text, 'Running on the CPU. GPU use is turned off.');
  // A failed GPU does not hide a second, usable one.
  const two = view({ gpus: [{ ...arc, status: 'failed' }, { device: 'Radeon 780M', runtime: 'DirectML', status: 'verified' }] });
  assert.equal(headline(two).text, 'Ready on Radeon 780M. It loads with your next search.');
});

test('encoder and GPU lines', () => {
  assert.equal(encoderLine(idle[0]), 'Not loaded. It loads with the next search.');
  assert.equal(encoderLine({ ...idle[0], loaded: true }), 'CPU');
  assert.equal(
    encoderLine({ ...idle[1], loaded: true, on_gpu: true, device: arc.device, runtime: 'DirectML' }),
    'Intel Arc 140V GPU (16GB) · DirectML'
  );
  assert.equal(gpuStatusText(arc), 'Checked: gives the same results as the CPU');
  assert.equal(gpuStatusText({ ...arc, status: 'unchecked' }), 'Not checked yet');
  assert.equal(
    gpuStatusText({ ...arc, status: 'failed', detail: 'output differed from the CPU' }),
    'Not used: its results differed from the CPU'
  );
  assert.match(gpuStatusText({ ...arc, status: 'failed', detail: 'RuntimeError: no adapter' }), /would not start/);
});
