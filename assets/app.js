const textInput = document.querySelector('#text-input');
const charCount = document.querySelector('#char-count');
const speakBtn = document.querySelector('#speak-btn');
const stopBtn = document.querySelector('#stop-btn');
const volume = document.querySelector('#volume');
const volumeValue = document.querySelector('#volume-value');
const boost = document.querySelector('#boost');
const statusEl = document.querySelector('#status');

const ui = new WebUI();

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = `status ${kind}`;
}

function updateCount() {
  charCount.textContent = `${textInput.value.length} / ${textInput.maxLength}`;
}

function speak() {
  const text = textInput.value.trim();
  if (!text) {
    setStatus('Type something to say.', 'error');
    return;
  }
  ui.send_message('say', { text });
  setStatus('Sending…', 'busy');
}

speakBtn.addEventListener('click', speak);
stopBtn.addEventListener('click', () => ui.send_message('stop'));
textInput.addEventListener('input', updateCount);
textInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    speak();
  }
});

volume.addEventListener('input', () => (volumeValue.textContent = volume.value));
volume.addEventListener('change', () => ui.send_message('volume', { volume: Number(volume.value) }));
boost.addEventListener('change', () => ui.send_message('boost', { boost: boost.checked }));

ui.on_connect(() => setStatus('Ready.', 'idle'));
ui.on_disconnect(() => setStatus('Disconnected from the board.', 'error'));

ui.on_message('settings', (data) => {
  volume.value = data.volume;
  volumeValue.textContent = data.volume;
  boost.checked = data.boost;
  textInput.maxLength = data.max_chars;
  updateCount();
});

ui.on_message('say_response', (data) => {
  if (!data.ok) setStatus(data.error, 'error');
});
ui.on_message('volume_response', (data) => {
  if (!data.ok) setStatus(data.error, 'error');
});

ui.on_message('speaking', (data) => setStatus(`Speaking: “${data.text}”`, 'busy'));
ui.on_message('idle', () => setStatus('Ready.', 'idle'));
ui.on_message('speech_error', (data) => setStatus(`Could not say “${data.text}”: ${data.error}`, 'error'));

updateCount();
