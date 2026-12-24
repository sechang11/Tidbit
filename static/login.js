const form = document.getElementById("login");
const error = document.getElementById("login-error");

form.onsubmit = async (event) => {
  event.preventDefault();
  error.hidden = true;
  try {
    const res = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("password").value }),
    });
    if (res.ok) return location.reload();
    error.textContent = (await res.json()).error;
  } catch {
    error.textContent = "Can't reach Tidbit. Check your connection, then try again.";
  }
  error.hidden = false;
};
