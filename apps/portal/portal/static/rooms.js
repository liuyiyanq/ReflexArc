// Meeting room grid: clicking an open slot opens the booking modal; clicking a booked meeting opens details (own bookings can be cancelled)
(() => {
  const open = (id) => { document.getElementById(id).hidden = false; };
  document.querySelectorAll(".slot-free").forEach((b) => b.addEventListener("click", () => {
    document.getElementById("book-room").value = b.dataset.room;
    document.getElementById("book-hour").value = b.dataset.hour;
    document.getElementById("book-where").textContent = `${b.dataset.room} · ${document.querySelector(".days a.active").textContent} starting at ${b.dataset.hour}:00`;
    document.getElementById("book-title").value = "";
    document.getElementById("book-hours").value = "1";
    open("book-modal");
    document.getElementById("book-title").focus();
  }));
  const me = document.querySelector(".sidebar .me").textContent.replace("User:", "").trim();
  document.querySelectorAll(".slot-busy").forEach((b) => b.addEventListener("click", () => {
    document.getElementById("detail-title").textContent = b.dataset.title;
    document.getElementById("detail-time").textContent = b.dataset.time;
    document.getElementById("detail-owner").textContent = b.dataset.owner;
    const form = document.getElementById("cancel-form");
    form.action = `/bookings/${b.dataset.id}/cancel`;
    form.hidden = b.dataset.owner !== me;
    open("detail-modal");
  }));
})();
