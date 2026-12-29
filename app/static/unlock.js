const byId = (id) => document.getElementById(id);
const form = byId('form');
const pin = byId('pin');
const again = byId('again');
const message = byId('message');
const token = new URLSearchParams(location.hash.slice(1)).get('t') || '';
let setting = false;

async function post(path, body) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  const error = new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Please try again.');
  error.final = response.status === 401 || response.status === 423;
  throw error;
}

function show(text, done) {
  message.textContent = text;
  message.classList.toggle('done', Boolean(done));
}

function fail(error) {
  show(error instanceof TypeError ? 'No connection. Check your internet and try again.' : error.message);
  if (error.final) form.hidden = true;
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (setting && pin.value !== again.value) {
    show('The two PINs do not match.');
    return;
  }
  byId('send').disabled = true;
  show('');
  try {
    await post('/v1/pin', { token, pin: pin.value });
    form.hidden = true;
    history.replaceState(null, '', '/unlock');
    show(setting ? 'PIN saved. Go back to WhatsApp.' : 'Unlocked. Your answer is on its way in WhatsApp.', true);
  } catch (error) {
    fail(error);
  } finally {
    pin.value = '';
    again.value = '';
    byId('send').disabled = false;
  }
});

post('/v1/pin/check', { token }).then(({ purpose }) => {
  setting = purpose === 'setpin';
  if (setting) {
    byId('title').textContent = 'Choose a PIN';
    byId('hint').textContent = '4 to 12 digits. Do not use your M-Pesa PIN.';
    byId('send').textContent = 'Save PIN';
    byId('again-row').hidden = false;
    again.required = true;
  }
  form.hidden = false;
  pin.focus();
}).catch(fail);
