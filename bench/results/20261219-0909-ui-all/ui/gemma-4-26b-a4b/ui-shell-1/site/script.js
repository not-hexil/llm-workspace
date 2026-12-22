const state = {
    wall: 1,
    time: null,
    accentColor: '#d4af37',
    accentLight: '#f1d592',
    accentDark: '#a67c00'
};

function init() {
    const params = new URLSearchParams(window.location.search);
    state.wall = parseInt(params.get('wall')) || 1;
    state.time = params.get('time');

    applyWallpaper();
    sampleColors();
    startClock();
    setupInteractions();
    generateCalendar();
}

function applyWallpaper() {
    const container = document.getElementById('wallpaper-container');
    container.style.backgroundImage = `url('assets/wall-${state.wall}.jpg')`;
}

async function sampleColors() {
    const img = new Image();
    img.src = `assets/wall-${state.wall}.jpg`;
    img.crossOrigin = "Anonymous";

    img.onload = () => {
        const canvas = document.getElementById('color-sampler');
        const ctx = canvas.getContext('2d');
        canvas.width = img.width;
        canvas.height = img.height;
        ctx.drawImage(img, 0, 0);

        // Sample colors from a few points
        // We want an accent color that is prominent but works for dark theme
        // Let's pick a point that isn't too bright or too dark
        const points = [
            {x: 0.5, y: 0.5},
            {x: 0.2, y: 0.2},
            {x: 0.8, y: 0.8},
            {x: 0.5, y: 0.8},
            {x: 0.8, y: 0.2}
        ];

        let colors = points.map(p => {
            const data = ctx.getImageData(img.width * p.x, img.height * p.y, 1, 1).data;
            return {r: data[0], g: data[1], b: data[2]};
        });

        // Find a color that is somewhat "vibrant" or just average
        // For simplicity, let's just take the average of all sampled colors
        let avgR = 0, avgG = 0, avgB = 0;
        colors.forEach(c => {
            avgR += c.r;
            avgG += c.g;
            avgB += c.b;
        });
        avgR = Math.floor(avgR / colors.length);
        avgG = Math.floor(avgG / colors.length);
        avgB = Math.floor(avgB / colors.length);

        // To keep it dark-locked, we'll mix it with some darkness if it's too bright
        // Or just use it as an accent.
        const hex = rgbToHex(avgR, avgG, avgB);
        
        // We want the accent to be a bit more saturated/vibrant
        // But for now, let's just set it.
        // A better way: find the most dominant color or use a color extraction lib.
        // Since we are offline, we do it manually.
        
        // Let's try to make it a bit more "brass-like" or "jewel-like" if it's too dull.
        // Actually, let's just use the sampled color as the accent.
        
        setAccent(avgR, avgG, avgB);
    };
}

function rgbToHex(r, g, b) {
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
}

function setAccent(r, g, b) {
    // Ensure it's not too bright for a dark theme
    // We'll create lighter and darker versions
    const accent = rgbToHex(r, g, b);
    
    // Simple way to get light/dark:
    // For dark theme, accent should be the color.
    // We'll use the sampled color as the primary accent.
    
    // Let's refine the colors to be more "premium"
    // We'll use a slightly desaturated and darkened version for dark-lock
    // But the prompt says "wallpaper-reactive".
    
    document.documentElement.style.setProperty('--accent-color', accent);
    document.documentElement.style.setProperty('--accent-light', `rgba(${r+40}, ${g+40}, ${b+40}, 0.8)`);
    document.documentElement.style.setProperty('--accent-dark', `rgba(${r-40}, ${g-40}, ${b-40}, 1)`);
}

function startClock() {
    const update = () => {
        let now = new Date();
        
        if (state.time) {
            const [hours, minutes] = state.time.split(':').map(Number);
            now.setHours(hours, minutes, 0, 0);
        }

        const h = now.getHours();
        const m = now.getMinutes();
        const s = now.getSeconds();

        const hDeg = (h % 12) * 30 + m * 0.5;
        const mDeg = m * 6 + s * 0.1;
        const sDeg = s * 6;

        document.querySelector('.hour-hand').style.transform = `translateX(-50%) rotate(${hDeg}deg)`;
        document.querySelector('.minute-hand').style.transform = `translateX(-50%) rotate(${mDeg}deg)`;
        document.querySelector('.second-hand').style.transform = `translateX(-50%) rotate(${sDeg}deg)`;

        document.getElementById('clock-date').textContent = now.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' });

        if (!state.time) {
            requestAnimationFrame(update);
        }
    };

    // Initial call
    update();
    // If not frozen, use requestAnimationFrame loop
    if (!state.time) {
        // For seconds, we need more frequent updates
        setInterval(() => {
            update();
        }, 1000);
    }
}

function setupInteractions() {
    const dashboard = document.getElementById('dashboard');
    const closeBtn = document.querySelector('.close-btn');
    
    // Toggle dashboard on sidebar click (let's say clicking the workspace indicators)
    document.querySelector('.workspace-indicators').addEventListener('click', () => {
        dashboard.classList.toggle('hidden');
    });

    closeBtn.addEventListener('click', () => {
        dashboard.classList.add('hidden');
    });

    // Add clock ticks
    const clockFace = document.querySelector('.clock-face');
    for (let i = 0; i < 60; i++) {
        const tick = document.createElement('div');
        tick.className = 'tick';
        tick.style.transform = `rotate(${i * 6}deg) translate(0, -150px)`;
        if (i % 5 === 0) {
            tick.style.height = '15px';
            tick.style.width = '3px';
            tick.style.background = 'var(--accent-color)';
        }
        clockFace.appendChild(tick);
    }
}

function generateCalendar() {
    const cal = document.getElementById('calendar-mini');
    const now = new Date();
    const month = now.getMonth();
    const year = now.getFullYear();
    
    const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let html = `<div style="font-family: 'Cinzel', serif; margin-bottom: 10px;">${monthNames[month]} ${year}</div>`;
    html += `<div style="display: grid; grid-template-columns: repeat(7, 1fr); font-size: 0.7rem; gap: 5px;">`;
    
    // Simple calendar rendering
    const firstDay = new Date(year, month, 1).getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();

    for (let i = 0; i < firstDay; i++) {
        html += `<div></div>`;
    }
    for (let d = 1; d <= daysInMonth; d++) {
        const isToday = d === now.getDate() ? 'style="color: var(--accent-color); font-weight: bold;"' : '';
        html += `<div ${isToday}>${d}</div>`;
    }
    html += `</div>`;
    cal.innerHTML = html;
}

window.onload = init;
