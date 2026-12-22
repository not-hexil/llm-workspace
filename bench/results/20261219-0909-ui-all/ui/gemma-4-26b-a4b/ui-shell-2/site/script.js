document.addEventListener('DOMContentLoaded', () => {
    const urlParams = new URLSearchParams(window.location.search);
    const wallParam = urlParams.get('wall') || '1';
    const timeParam = urlParams.get('time');

    const desktop = document.getElementById('desktop');
    const wallpaperLayer = document.getElementById('wallpaper-layer');
    const overlay = document.getElementById('overlay');

    // 1. Set Wallpaper
    const wallpaperPath = `assets/wall-${wallParam}.jpg`;
    wallpaperLayer.style.backgroundImage = `url('${wallpaperPath}')`;

    // 2. Extract Colors from Wallpaper
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    const img = new Image();
    img.src = wallpaperPath;
    img.crossOrigin = "Anonymous"; // In case of CORS issues, though not expected here
    img.onload = () => {
        canvas.width = img.width;
        canvas.height = img.height;
        ctx.drawImage(img, 0, 0);
        
        // Sample colors: center
        const centerX = img.width / 2;
        const centerY = img.height / 2;
        const pixelData = ctx.getImageData(centerX, centerY, 1, 1).data;
        
        const r = pixelData[0];
        const g = pixelData[1];
        const b = pixelData[2];

        const accentColor = `rgb(${r}, ${g}, ${b})`;
        
        document.documentElement.style.setProperty('--accent-color', accentColor);
        document.documentElement.style.setProperty('--accent-bg', `rgba(${r}, ${g}, ${b}, 0.2)`);
        
        // Darkened version for surfaces
        document.documentElement.style.setProperty('--surface-bg', `rgba(${r * 0.05}, ${g * 0.05}, ${b * 0.05}, 0.85)`);
        document.documentElement.style.setProperty('--surface-text', '#e0e0e0');
        document.documentElement.style.setProperty('--surface-shadow-light', 'rgba(255, 255, 255, 0.05)');
        document.documentElement.style.setProperty('--surface-shadow-dark', 'rgba(0, 0, 0, 0.6)');
        document.documentElement.style.setProperty('--overlay-bg', 'rgba(0, 0, 0, 0.4)');

        // Initialize everything
        initClock(timeParam);
        initDashboard();
        initNotifications();
        initGauges();
    };

    function initClock(frozenTime) {
        const hourHand = document.querySelector('.hour-hand');
        const minuteHand = document.querySelector('.minute-hand');
        const secondHand = document.querySelector('.second-hand');
        const clockText = document.getElementById('top-clock');
        const dateDisplay = document.getElementById('top-date');
        const dateComplication = document.getElementById('date-complication');
        const moonPhase = document.getElementById('moon-phase');

        function updateClock() {
            let now = new Date();

            if (frozenTime) {
                const [hours, minutes] = frozenTime.split(':').map(Number);
                now.setHours(hours, minutes, 0, 0);
            }

            const seconds = now.getSeconds();
            const minutes = now.getMinutes();
            const hours = now.getHours();

            const secDeg = (seconds / 60) * 360;
            const minDeg = ((minutes + seconds / 60) / 60) * 360;
            const hourDeg = ((hours % 12 + minutes / 60) / 12) * 360;

            secondHand.style.transform = `translateX(-50%) rotate(${secDeg}deg)`;
            minuteHand.style.transform = `translateX(-50%) rotate(${minDeg}deg)`;
            hourHand.style.transform = `translateX(-50%) rotate(${hourDeg}deg)`;

            clockText.textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
            
            // Use a fixed date for the "1892" aesthetic if needed, or just live
            const dateOptions = { day: 'numeric', month: 'short' };
            dateDisplay.textContent = now.toLocaleDateString('en-GB', dateOptions).toUpperCase();
            dateComplication.textContent = now.getDate();

            // Moon phase (fake)
            const phase = (now.getDate() % 28) / 28; 
            const illumination = Math.cos(phase * 2 * Math.PI); 
            moonPhase.style.boxShadow = `inset ${illumination * 15}px 0 10px rgba(0,0,0,0.8)`;
        }

        if (frozenTime) {
            updateClock();
        } else {
            setInterval(updateClock, 1000);
            updateClock();
        }
    }

    function initDashboard() {
        const dashboard = document.getElementById('dashboard');
        const sideBarFooter = document.querySelector('.side-bar-footer');

        sideBarFooter.addEventListener('click', () => {
            dashboard.classList.toggle('hidden');
        });

        const calendarGrid = document.querySelector('.calendar-grid');
        const days = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
        days.forEach(d => {
            const el = document.createElement('div');
            el.textContent = d;
            el.style.fontWeight = 'bold';
            el.style.opacity = '0.5';
            calendarGrid.appendChild(el);
        });

        for (let i = 1; i <= 31; i++) {
            const el = document.createElement('div');
            el.textContent = i;
            if (i === 24) {
                el.style.color = 'var(--accent-color)';
                el.style.fontWeight = 'bold';
            }
            calendarGrid.appendChild(el);
        }
    }

    function initNotifications() {
        const container = document.getElementById('notifications-container');
        
        const addNotification = (title, text) => {
            const notif = document.createElement('div');
            notif.className = 'notification';
            notif.innerHTML = `
                <div style="font-weight:bold; margin-bottom:5px;">${title}</div>
                <div style="font-size:0.9rem; opacity:0.8;">${text}</div>
            `;
            container.appendChild(notif);
            setTimeout(() => {
                notif.style.opacity = '0';
                setTimeout(() => notif.remove(), 500);
            }, 5000);
        };

        setTimeout(() => addNotification('System', 'Update complete. Restart required.'), 3000);
        setTimeout(() => addNotification('Chopin', 'Now playing: Nocturne'), 5000);
    }

    function initGauges() {
        const cpuFill = document.querySelector('#cpu-gauge .mini-gauge-fill');
        const ramFill = document.querySelector('#ram-gauge .mini-gauge-fill');

        setInterval(() => {
            const cpu = Math.floor(Math.random() * 30) + 10;
            const ram = Math.floor(Math.random() * 15) + 55;
            if (cpuFill) cpuFill.style.width = `${cpu}%`;
            if (ramFill) ramFill.style.width = `${ram}%`;
        }, 3000);
    }
});
