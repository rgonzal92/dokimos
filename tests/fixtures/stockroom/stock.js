const get = (id) => document.getElementById(id);
const endpoint = `/api/items/${encodeURIComponent(location.pathname.split("/").at(-1))}`;
const status = get("status");

async function show() {
  const response = await fetch(endpoint);
  const item = await response.json();
  get("label").textContent = response.ok ? item.label : item.error;
  if (response.ok) get("quantity").value = item.quantity;
}

get("save").onclick = async () => {
  const response = await fetch(endpoint, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ quantity: Number(get("quantity").value) }),
  });
  status.textContent = response.ok ? "Quantity saved" : (await response.json()).error;
};

get("export").onclick = async () => {
  const response = await fetch("/api/admin/export");
  status.textContent = (await response.json()).error;
};

void show();
