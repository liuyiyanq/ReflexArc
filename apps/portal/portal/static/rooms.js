// 会议室网格：点空闲格子弹出预订框，点已预订的会议弹出详情（自己的预订可以取消）
(() => {
  const open = (id) => { document.getElementById(id).hidden = false; };
  document.querySelectorAll(".slot-free").forEach((b) => b.addEventListener("click", () => {
    document.getElementById("book-room").value = b.dataset.room;
    document.getElementById("book-hour").value = b.dataset.hour;
    document.getElementById("book-where").textContent = `${b.dataset.room} · ${document.querySelector(".days a.active").textContent} ${b.dataset.hour}:00 开始`;
    document.getElementById("book-title").value = "";
    document.getElementById("book-hours").value = "1";
    open("book-modal");
    document.getElementById("book-title").focus();
  }));
  const me = document.querySelector(".sidebar .me").textContent.replace("当前用户：", "").trim();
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
