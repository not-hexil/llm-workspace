/**
 * Horologium - Desktop Shell Preview
 */

document.addEventListener('DOMContentLoaded', () => {
    init();
});

async function init() {
    const params = new URLSearchParams(window.location.search);
    const wallNum = params.get('wall') || '1';
    const timeStr = params.get('time');

    const wallpaperUrl = `assets/wall-${wallNum}.jpg`;
    setupWallpaper(wallpaperUrl);
    await sampleColors(wallpaperUrl);
    
    setupClock(timeStr);
    setupDashboard();
    setupNotifications();
    setupStats();
    setupCalendar();
    
    document.getElementById('menu-trigger').addEventListener('click', () => {
        document.getElementById('dashboard').classList.toggle('hidden');
    });
}

function setupWallpaper(url) {
    const wp = document.getElementById('wallpaper');
    wp.style.backgroundImage = `url('${url}')`;
}

async function sampleColors(url) {
    const img = new Image();
    img.src = url;
    await img.decode();

    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    canvas.width = 50;
    canvas.height = 50;
    ctx.drawImage(img, 0, 0, 50, 50);

    const imageData = ctx.getImageData(0, 0, 50, 50).data;
    
    let bestColor = {r: 212, g: 175, b: 55};
    let maxScore = -1;

    for (let i = 0; i < imageData.length; i += 4) {
        const r = imageData[i];
        const g = imageData[i+1];
        const b = imageData[i+2];
        const a = imageData[i+3];
        if (a < 128) continue;

        const l = 0.299 * r + 0.587 * g + 0.114 * b;
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const s = max === 0 ? 0 : (max - min) / max;
        
        let score = s * 100;
        if (l > 40 && l < 200) {
            score += 50;
        } else {
            score -= 50;
        }

        if (score > maxScore) {
            maxScore = score;
            bestColor = {r, g, b};
        }
    }

    document.documentElement.style.setProperty('--accent-color', `rgb(${bestColor.r}, ${bestColor.g}, ${bestColor.b})`);
}

function setupClock(timeStr) {
    const timeEl = document.getElementById('clock-time');
    const dateEl = document.getElementById('clock-date');

    function update() {
        let now = new Date();
        if (timeStr) {
            const [hours, minutes] = timeStr.split(':').map(Number);
            now.setHours(hours);
            now.setMinutes(minutes);
            now.setSeconds(0);
        }

        const h = String(now.getHours()).padStart(2, '0');
        const m = String(now.getMinutes()).padStart(2, '0');
        timeEl.textContent = `${h}:${m}`;

        const options = { weekday: 'long', month: 'long', day: 'numeric' };
        dateEl.textContent = now.toLocaleDateString('en-US', options);
    }

    if (timeStr) {
        update();
    } else {
        setInterval(update, 1000);
        update();
    }
}

function setupDashboard() {}

function setupNotifications() {
    const container = document.getElementById('notifications');
    const notifs = [
        { title: 'System Update', body: 'The gears are well-oiled.', icon: 'settings' },
        { title: 'New Message', body: 'The clock tower chimed.', icon: 'mail' },
        { title: 'Battery', body: 'Wind your spring soon.', icon: 'battery_alert' }
    ];

    notifs.forEach((n, i) => {
        setTimeout(() => {
            const el = document.createElement('div');
            el.className = 'notification';
            el.innerHTML = `
                <div class="notif-icon">
                    <span class="material-symbols-rounded">${n.icon}</span>
                </div>
                <div class="notif-content">
                    <div class="notif-title">${n.title}</div>
                    <div class="notif-body">${n.body}</div>
                </div>
            `;
            container.appendChild(el);
            
            setTimeout(() => {
                el.style.opacity = '0';
                el.style.transform = 'translateX(120%)';
                el.style.transition = 'all 0.5s ease';
                setTimeout(() => el.remove(), 500);
            }, 4000);
        }, 500 + i * 800);
    });
}

function setupStats() {
    const cpuGauge = document.getElementById('cpu-gauge');
    const ramGauge = document.getElementById('ram-gauge');

    setInterval(() => {
        const cpu = Math.floor(Math.random() * 30) + 10;
        const ram = Math.floor(Math.random() * 15) + 45;
        if (cpuGauge) cpuGauge.style.width = `${cpu}%`;
        if (ramGauge) ramGauge.style.width = `${ram}%`;
    }, 2000);
}

function setupCalendar() {
    const grid = document.getElementById('calendar-grid');
    if (!grid) return;
    const daysOfWeek = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
    
    daysOfWeek.forEach(d => {
        const el = document.createElement('div');
        el.className = 'calendar-day weekday';
        el.textContent = d;
        grid.appendChild(el);
    });

    const now = new Date();
    const today = now.getDate();
    const firstDay = new Date(now.getFullYear(), now.getMonth(), 1).getDay();

    for (let i = 0; i < firstDay; i++) {
        const el = document.createElement('div');
        el.className = 'calendar-day';
        grid.appendChild(el);
    }

    const daysInMonth = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
    for (let i = 1; i <= daysInMonth; i++) {
        const el = document.createElement('div');
        el.className = 'calendar-day';
        if (i === today) el.classList.add('today');
        el.textContent = i;
        grid.appendChild(el);
    }
}
