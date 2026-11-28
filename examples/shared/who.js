const m = document.cookie.match(/(?:^|; )demo_user=([^;]+)/);
document.getElementById("who").textContent = m ? decodeURIComponent(m[1]) : "nobody (open /login?as=manager)";
