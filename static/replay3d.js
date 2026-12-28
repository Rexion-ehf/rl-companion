import * as THREE from './three.module.min.js';
import { OrbitControls } from './OrbitControls.js';

const S = 0.01;
const FX = 4096 * S;
const FY = 5120 * S;
const FZ = 2044 * S;
const GX = 893 * S;
const GZ = 642 * S;
const GD = 820 * S;

export class Replay3DViewer {
  constructor(mountEl) {
    this.mountEl = mountEl;
    this.data = null;
    this.playing = false;
    this.speed = 1.0;
    this.frameFloat = 0;
    this.lastRafTs = 0;
    this.camPreset = 'free';
    this.trailMode = 'ball';
    this.trailSec = 5;
    this.heatMode = 'off';
    this.hiddenPlayers = new Set();
    this.rafId = null;
    this.disposed = false;

    this._initScene();
    this._bindResize();
    this._loop = this._loop.bind(this);
    this.rafId = requestAnimationFrame(this._loop);
  }

  _initScene() {
    const w = this.mountEl.clientWidth || 800;
    const h = this.mountEl.clientHeight || 400;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x0a0e1a);

    this.camera = new THREE.PerspectiveCamera(48, w / h, 0.5, 450);
    this.camera.position.set(66, 48, 66);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    this.renderer.setSize(w, h);
    this.renderer.domElement.style.width = '100%';
    this.renderer.domElement.style.height = '100%';
    this.renderer.domElement.style.display = 'block';
    this.renderer.domElement.style.touchAction = 'none';
    this.mountEl.innerHTML = '';
    this.mountEl.appendChild(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.maxDistance = 210;
    this.controls.minDistance = 12;
    this.controls.maxPolarAngle = Math.PI * 0.49;
    this.controls.target.set(0, 3, 0);
    this.controls.addEventListener('start', () => {
      if (this.camPreset === 'behind') {
        this.camPreset = 'free';
        if (this.onPresetChange) this.onPresetChange('free');
      }
    });

    this.scene.add(new THREE.AmbientLight(0xffffff, 0.72));
    const dir = new THREE.DirectionalLight(0xffffff, 0.85);
    dir.position.set(35, 80, 25);
    this.scene.add(dir);

    this._buildPitch();
    this._buildHeatmapMesh();
    this._buildBall();

    this.carGroup = new THREE.Group();
    this.scene.add(this.carGroup);
    this.trailGroup = new THREE.Group();
    this.scene.add(this.trailGroup);
    this.cars = {};
    this.trails = {};
  }

  _line(pts, color, opacity = 0.85) {
    const geom = new THREE.BufferGeometry().setFromPoints(pts.map(p => new THREE.Vector3(p[0], p[1], p[2])));
    const mat = new THREE.LineBasicMaterial({ color, transparent: opacity < 1, opacity });
    return new THREE.Line(geom, mat);
  }

  _buildPitch() {
    const g = new THREE.Group();
    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(FX * 2, FY * 2),
      new THREE.MeshBasicMaterial({ color: 0x101829, side: THREE.DoubleSide })
    );
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.05;
    g.add(floor);

    const gridPts = [];
    for (let x = -FX; x <= FX + 0.1; x += FX / 4) gridPts.push([x, 0.02, -FY], [x, 0.02, FY]);
    for (let z = -FY; z <= FY + 0.1; z += FY / 6) gridPts.push([-FX, 0.02, z], [FX, 0.02, z]);
    const gg = new THREE.BufferGeometry().setFromPoints(gridPts.map(p => new THREE.Vector3(p[0], p[1], p[2])));
    g.add(new THREE.LineSegments(gg, new THREE.LineBasicMaterial({ color: 0x1f2d4a, transparent: true, opacity: 0.45 })));

    g.add(this._line([[-FX, 0.06, -FY], [FX, 0.06, -FY], [FX, 0.06, FY], [-FX, 0.06, FY], [-FX, 0.06, -FY]], 0x4b6a9b, 0.95));
    g.add(this._line([[-FX, FZ, -FY], [FX, FZ, -FY], [FX, FZ, FY], [-FX, FZ, FY], [-FX, FZ, -FY]], 0x263554, 0.35));
    for (const [cx, cz] of [[-FX, -FY], [FX, -FY], [FX, FY], [-FX, FY]]) {
      g.add(this._line([[cx, 0, cz], [cx, FZ, cz]], 0x263554, 0.35));
    }

    g.add(this._line([[-FX, 0.08, 0], [FX, 0.08, 0]], 0x6b84ad, 0.8));
    const cPts = [];
    for (let i = 0; i <= 48; i++) {
      const a = (i / 48) * Math.PI * 2;
      cPts.push([Math.cos(a) * 9.5, 0.08, Math.sin(a) * 9.5]);
    }
    g.add(this._line(cPts, 0x6b84ad, 0.8));

    const t3 = FY / 3;
    g.add(this._line([[-FX, 0.05, -t3], [FX, 0.05, -t3]], 0x33476b, 0.45));
    g.add(this._line([[-FX, 0.05, t3], [FX, 0.05, t3]], 0x33476b, 0.45));

    const addGoal = (sign, color) => {
      const z0 = sign * FY, z1 = sign * (FY + GD);
      const bx = GX * 1.9, bz = sign * (FY - 11.5);
      g.add(this._line([[-bx, 0.08, z0], [-bx, 0.08, bz], [bx, 0.08, bz], [bx, 0.08, z0]], color, 0.65));
      g.add(this._line([[-GX, 0, z0], [-GX, GZ, z0], [GX, GZ, z0], [GX, 0, z0]], color, 1.0));
      g.add(this._line([[-GX, 0, z1], [-GX, GZ, z1], [GX, GZ, z1], [GX, 0, z1], [-GX, 0, z1]], color, 0.65));
      for (const [x, y] of [[-GX, 0], [-GX, GZ], [GX, GZ], [GX, 0]]) {
        g.add(this._line([[x, y, z0], [x, y, z1]], color, 0.65));
      }
      const gp = new THREE.Mesh(
        new THREE.PlaneGeometry(GX * 2, GZ),
        new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.14, side: THREE.DoubleSide })
      );
      gp.position.set(0, GZ / 2, z1);
      g.add(gp);
    };
    addGoal(-1, 0x2f8cff);
    addGoal(1, 0xff8a1f);
    this.scene.add(g);
  }

  _buildHeatmapMesh() {
    this.heatCanvas = document.createElement('canvas');
    this.heatCanvas.width = 96;
    this.heatCanvas.height = 120;
    this.heatTex = new THREE.CanvasTexture(this.heatCanvas);
    this.heatTex.minFilter = THREE.LinearFilter;
    this.heatTex.magFilter = THREE.LinearFilter;
    const mat = new THREE.MeshBasicMaterial({
      map: this.heatTex, transparent: true, opacity: 0.82, depthWrite: false, side: THREE.DoubleSide
    });
    this.heatMesh = new THREE.Mesh(new THREE.PlaneGeometry(FX * 2, FY * 2), mat);
    this.heatMesh.rotation.x = -Math.PI / 2;
    this.heatMesh.position.y = 0.12;
    this.heatMesh.visible = false;
    this.scene.add(this.heatMesh);
  }

  _buildBall() {
    const geo = new THREE.SphereGeometry(1.15, 16, 14);
    const mat = new THREE.MeshStandardMaterial({ color: 0xf4f8ff, emissive: 0x38bdf8, emissiveIntensity: 0.35, roughness: 0.25 });
    this.ballMesh = new THREE.Mesh(geo, mat);
    this.scene.add(this.ballMesh);

    const rGeo = new THREE.RingGeometry(0.9, 1.35, 24);
    const rMat = new THREE.MeshBasicMaterial({ color: 0x7dd3fc, transparent: true, opacity: 0.55, side: THREE.DoubleSide });
    this.ballShadow = new THREE.Mesh(rGeo, rMat);
    this.ballShadow.rotation.x = -Math.PI / 2;
    this.ballShadow.position.y = 0.14;
    this.scene.add(this.ballShadow);
  }

  _makeCarMesh(player) {
    const g = new THREE.Group();
    const baseCol = player.team === 0 ? 0x2f8cff : 0xff8a1f;
    const bodyCol = player.is_me ? 0xffd54f : baseCol;

    const body = new THREE.Mesh(
      new THREE.BoxGeometry(2.3, 0.75, 1.25),
      new THREE.MeshStandardMaterial({
        color: bodyCol,
        emissive: player.is_me ? 0x6b4f00 : (player.team === 0 ? 0x0b2c66 : 0x5c2800),
        emissiveIntensity: 0.45,
        roughness: 0.35,
      })
    );
    body.position.y = 0.45;
    g.add(body);

    const cab = new THREE.Mesh(
      new THREE.BoxGeometry(1.1, 0.48, 0.95),
      new THREE.MeshStandardMaterial({ color: 0xe6eefc, roughness: 0.2 })
    );
    cab.position.set(-0.15, 0.95, 0);
    g.add(cab);

    const nose = new THREE.Mesh(
      new THREE.ConeGeometry(0.45, 0.9, 6),
      new THREE.MeshBasicMaterial({ color: 0xffffff })
    );
    nose.rotation.z = -Math.PI / 2;
    nose.position.set(1.5, 0.48, 0);
    g.add(nose);

    if (player.is_me) {
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(1.7, 2.2, 24),
        new THREE.MeshBasicMaterial({ color: 0xffd54f, transparent: true, opacity: 0.9, side: THREE.DoubleSide })
      );
      ring.rotation.x = -Math.PI / 2;
      ring.position.y = 0.16;
      g.add(ring);
    }
    return g;
  }

  loadData(data) {
    this.data = data;
    this.frameFloat = 0;
    this.playing = false;
    this.hiddenPlayers.clear();

    while (this.carGroup.children.length) this.carGroup.remove(this.carGroup.children[0]);
    while (this.trailGroup.children.length) this.trailGroup.remove(this.trailGroup.children[0]);
    this.cars = {};
    this.trails = {};

    if (!data || !data.frames || !data.frames.length) return;

    for (const p of (data.players || [])) {
      const mesh = this._makeCarMesh(p);
      this.carGroup.add(mesh);
      this.cars[p.idx] = { mesh, player: p };

      const maxPts = data.frames.length;
      const posArr = new Float32Array(maxPts * 3);
      const tGeo = new THREE.BufferGeometry();
      tGeo.setAttribute('position', new THREE.BufferAttribute(posArr, 3));
      tGeo.setDrawRange(0, 0);
      const tCol = p.is_me ? 0xffd54f : (p.team === 0 ? 0x4ea3ff : 0xff9f45);
      const tLine = new THREE.Line(tGeo, new THREE.LineBasicMaterial({ color: tCol, transparent: true, opacity: p.is_me ? 0.95 : 0.65 }));
      tLine.frustumCulled = false;
      this.trailGroup.add(tLine);
      this.trails['p' + p.idx] = { line: tLine, arr: posArr };
    }

    const bArr = new Float32Array(data.frames.length * 3);
    const bGeo = new THREE.BufferGeometry();
    bGeo.setAttribute('position', new THREE.BufferAttribute(bArr, 3));
    bGeo.setDrawRange(0, 0);
    const bLine = new THREE.Line(bGeo, new THREE.LineBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.9 }));
    bLine.frustumCulled = false;
    this.trailGroup.add(bLine);
    this.trails.ball = { line: bLine, arr: bArr };

    this._rebuildHeatmap();
    this._applyFrame(0);
    this.setPreset('free');
  }

  setPlaying(v) { this.playing = !!v; this.lastRafTs = performance.now(); }
  setSpeed(s) { this.speed = Number(s) || 1.0; }
  setTrailMode(m) { this.trailMode = m; this._updateTrails(Math.floor(this.frameFloat)); }
  setTrailSec(sec) { this.trailSec = Number(sec) || 0; this._updateTrails(Math.floor(this.frameFloat)); }
  setHeatMode(m) { this.heatMode = m; this._rebuildHeatmap(); }

  togglePlayer(idx) {
    if (this.hiddenPlayers.has(idx)) this.hiddenPlayers.delete(idx);
    else this.hiddenPlayers.add(idx);
    if (this.cars[idx]) this.cars[idx].mesh.visible = !this.hiddenPlayers.has(idx);
    this._updateTrails(Math.floor(this.frameFloat));
  }

  seekToFraction(frac) {
    if (!this.data || !this.data.frames.length) return;
    const f = Math.max(0, Math.min(1, frac));
    this.frameFloat = f * (this.data.frames.length - 1);
    this._applyFrame(Math.floor(this.frameFloat));
  }

  seekToTime(sec) {
    if (!this.data || !this.data.frames.length) return;
    const frames = this.data.frames;
    let lo = 0, hi = frames.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (frames[mid][0] < sec) lo = mid + 1; else hi = mid;
    }
    this.frameFloat = lo;
    this._applyFrame(lo);
  }

  setPreset(preset) {
    this.camPreset = preset;
    if (preset === 'top') {
      this.camera.position.set(0.01, 118, 0.01);
      this.controls.target.set(0, 0, 0);
    } else if (preset === 'side') {
      this.camera.position.set(96, 36, 0);
      this.controls.target.set(0, 4, 0);
    } else if (preset === 'free') {
      this.camera.position.set(66, 48, 66);
      this.controls.target.set(0, 3, 0);
    }
    this.controls.update();
    if (this.onPresetChange) this.onPresetChange(preset);
  }

  _rebuildHeatmap() {
    if (!this.data || this.heatMode === 'off') {
      this.heatMesh.visible = false;
      return;
    }
    const W = 48, H = 60;
    const grid = new Float32Array(W * H);
    const meObj = (this.data.players || []).find(p => p.is_me);
    const meIdx = meObj ? meObj.idx : -1;
    const teamOf = {};
    for (const p of (this.data.players || [])) teamOf[p.idx] = p.team;

    const addPt = (rx, ry) => {
      const gx = Math.floor(((rx + 4096) / 8192) * W);
      const gy = Math.floor(((ry + 5120) / 10240) * H);
      if (gx >= 0 && gx < W && gy >= 0 && gy < H) grid[gy * W + gx] += 1;
    };

    for (const fr of this.data.frames) {
      if (this.heatMode === 'ball') {
        addPt(fr[1], fr[2]);
      } else {
        for (const c of fr[4]) {
          const pidx = c[0];
          if (this.heatMode === 'bmg' && pidx !== meIdx) continue;
          if (this.heatMode === 'blue' && teamOf[pidx] !== 0) continue;
          if (this.heatMode === 'orange' && teamOf[pidx] !== 1) continue;
          addPt(c[1], c[2]);
        }
      }
    }

    const sm = new Float32Array(W * H);
    let maxV = 1;
    for (let y = 0; y < H; y++) {
      for (let x = 0; x < W; x++) {
        let sum = 0;
        for (let dy = -1; dy <= 1; dy++) {
          const yy = y + dy;
          if (yy < 0 || yy >= H) continue;
          for (let dx = -1; dx <= 1; dx++) {
            const xx = x + dx;
            if (xx < 0 || xx >= W) continue;
            sum += grid[yy * W + xx] * (dx === 0 && dy === 0 ? 2 : 1);
          }
        }
        sm[y * W + x] = sum;
        if (sum > maxV) maxV = sum;
      }
    }

    const ctx = this.heatCanvas.getContext('2d');
    const cw = this.heatCanvas.width, ch = this.heatCanvas.height;
    ctx.clearRect(0, 0, cw, ch);
    const sx = cw / W, sy = ch / H;
    for (let y = 0; y < H; y++) {
      for (let x = 0; x < W; x++) {
        const v = Math.sqrt(sm[y * W + x] / maxV);
        if (v < 0.08) continue;
        const r = Math.min(255, Math.round(v > 0.5 ? 255 : v * 510));
        const g = Math.min(255, Math.round(v < 0.5 ? 160 + v * 190 : 255 - (v - 0.5) * 420));
        const b = Math.max(0, Math.round(255 * (1 - v * 1.8)));
        ctx.fillStyle = 'rgba(' + r + ',' + g + ',' + b + ',' + (v * 0.85).toFixed(2) + ')';
        ctx.fillRect(x * sx, y * sy, sx + 0.5, sy + 0.5);
      }
    }
    this.heatTex.needsUpdate = true;
    this.heatMesh.visible = true;
  }

  _updateTrails(idx) {
    if (!this.data || !this.data.frames.length) return;
    const frames = this.data.frames;
    const fps = this.data.fps || 12;
    const start = this.trailSec > 0 ? Math.max(0, idx - Math.round(this.trailSec * fps)) : 0;
    const showBall = this.trailMode === 'ball' || this.trailMode === 'both';
    const showPl = this.trailMode === 'players' || this.trailMode === 'both';

    const bt = this.trails.ball;
    if (bt) {
      bt.line.visible = showBall;
      if (showBall) {
        let k = 0;
        for (let i = start; i <= idx; i++) {
          const fr = frames[i];
          bt.arr[k++] = fr[1] * S;
          bt.arr[k++] = Math.max(0.25, fr[3] * S);
          bt.arr[k++] = fr[2] * S;
        }
        bt.line.geometry.attributes.position.needsUpdate = true;
        bt.line.geometry.setDrawRange(0, k / 3);
      }
    }

    for (const p of (this.data.players || [])) {
      const pt = this.trails['p' + p.idx];
      if (!pt) continue;
      const vis = showPl && !this.hiddenPlayers.has(p.idx);
      pt.line.visible = vis;
      if (!vis) continue;
      let k = 0;
      for (let i = start; i <= idx; i++) {
        const cars = frames[i][4];
        for (let j = 0; j < cars.length; j++) {
          if (cars[j][0] === p.idx) {
            pt.arr[k++] = cars[j][1] * S;
            pt.arr[k++] = Math.max(0.3, cars[j][3] * S);
            pt.arr[k++] = cars[j][2] * S;
            break;
          }
        }
      }
      pt.line.geometry.attributes.position.needsUpdate = true;
      pt.line.geometry.setDrawRange(0, k / 3);
    }
  }

  _applyFrame(idx) {
    if (!this.data || !this.data.frames.length) return;
    const fr = this.data.frames[Math.max(0, Math.min(this.data.frames.length - 1, idx))];
    const bx = fr[1] * S, bz = fr[2] * S, by = Math.max(0.95, fr[3] * S);
    this.ballMesh.position.set(bx, by, bz);
    this.ballShadow.position.set(bx, 0.14, bz);
    const shScale = Math.max(0.45, 1.3 - by * 0.04);
    this.ballShadow.scale.set(shScale, shScale, 1);

    const seen = new Set();
    let meCar = null;
    for (const c of fr[4]) {
      const [pidx, rx, ry, rz, yawDeg] = c;
      seen.add(pidx);
      const entry = this.cars[pidx];
      if (!entry) continue;
      entry.mesh.visible = !this.hiddenPlayers.has(pidx);
      entry.mesh.position.set(rx * S, Math.max(0.1, rz * S), ry * S);
      entry.mesh.rotation.y = -(yawDeg * Math.PI) / 180;
      if (entry.player.is_me) meCar = { x: rx * S, y: Math.max(0.1, rz * S), z: ry * S, yaw: (yawDeg * Math.PI) / 180 };
    }
    for (const k in this.cars) {
      if (!seen.has(Number(k))) this.cars[k].mesh.visible = false;
    }

    if (this.camPreset === 'behind' && meCar) {
      const dx = Math.cos(meCar.yaw), dz = Math.sin(meCar.yaw);
      const wantPos = new THREE.Vector3(meCar.x - dx * 16, meCar.y + 8.5, meCar.z - dz * 16);
      this.camera.position.lerp(wantPos, 0.18);
      this.controls.target.lerp(new THREE.Vector3(meCar.x + dx * 6, meCar.y + 2, meCar.z + dz * 6), 0.22);
    }

    this._updateTrails(idx);
    if (this.onFrame) this.onFrame(idx, fr[0], this.data.duration_s || 0);
  }

  _loop(ts) {
    if (this.disposed) return;
    this.rafId = requestAnimationFrame(this._loop);
    if (this.playing && this.data && this.data.frames.length > 1) {
      const dt = Math.min(0.1, (ts - (this.lastRafTs || ts)) / 1000);
      const fps = this.data.fps || 12;
      this.frameFloat += dt * fps * this.speed;
      if (this.frameFloat >= this.data.frames.length - 1) {
        this.frameFloat = this.data.frames.length - 1;
        this.playing = false;
        if (this.onPlayChange) this.onPlayChange(false);
      }
      this._applyFrame(Math.floor(this.frameFloat));
    }
    this.lastRafTs = ts;
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }

  _bindResize() {
    this._onResize = () => {
      if (!this.mountEl || this.disposed) return;
      const w = this.mountEl.clientWidth, h = this.mountEl.clientHeight;
      if (w > 0 && h > 0) {
        this.camera.aspect = w / h;
        this.camera.updateProjectionMatrix();
        this.renderer.setSize(w, h);
      }
    };
    window.addEventListener('resize', this._onResize);
  }

  resize() { this._onResize(); }

  dispose() {
    this.disposed = true;
    if (this.rafId) cancelAnimationFrame(this.rafId);
    window.removeEventListener('resize', this._onResize);
    this.controls.dispose();
    this.renderer.dispose();
  }
}
