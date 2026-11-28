import './shell.js';
import {api, tell} from './common.js';

document.querySelector('#login').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    await api('/login', 'POST', fields);
    location.reload();
  } catch (error) {
    tell(error.message, true);
    button.disabled = false;
  }
});
