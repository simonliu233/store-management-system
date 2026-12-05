"use strict";

// Keep only a short history of small luminance images. Recognition replies refer
// to the submitted frame, so move their boxes through that history before drawing.
class FaceOverlay {
  constructor() {
    this.work = document.createElement("canvas");
    this.ctx = this.work.getContext("2d", {willReadFrequently: true});
    this.frames = [];
    this.boxes = [];
  }

  sample(source, width, height, force = false) {
    const now = performance.now(), last = this.frames.at(-1);
    if (!force && last && now - last.time < 65) return last;
    const w = 160, h = Math.max(1, Math.round(height * w / width));
    if (this.work.width !== w || this.work.height !== h) {
      this.work.width = w;
      this.work.height = h;
      this.frames = [];
      this.boxes = [];
    }
    this.ctx.drawImage(source, 0, 0, w, h);
    const pixels = this.ctx.getImageData(0, 0, w, h).data;
    const gray = new Uint8Array(w * h);
    for (let i = 0; i < gray.length; i++) {
      gray[i] = (pixels[4*i] + 2*pixels[4*i+1] + pixels[4*i+2]) >> 2;
    }
    // Reduce aliasing when the face moves less than one tracking pixel.
    const smooth = gray.slice();
    for (let y = 1; y < h-1; y++) {
      for (let x = 1; x < w-1; x++) {
        const i = y*w+x;
        smooth[i] = (4*gray[i] + 2*(gray[i-1]+gray[i+1]+gray[i-w]+gray[i+w]) +
                     gray[i-w-1]+gray[i-w+1]+gray[i+w-1]+gray[i+w+1]) >> 4;
      }
    }
    const frame = {gray: smooth, w, h, scale: w / width, time: now};
    if (last) this.boxes = this.move(this.boxes, last, frame);
    this.frames.push(frame);
    if (this.frames.length > 44) this.frames.shift();
    return frame;
  }

  move(boxes, from, to) {
    if (to.time - from.time > 400 || from.h !== to.h) return [];
    const moved = [];
    for (const box of boxes) {
      const s = from.scale, points = [], values = [];
      for (let row = 1; row <= 5; row++) {
        for (let col = 1; col <= 5; col++) {
          const x = Math.round((box.x + box.w*col/6)*s), y = Math.round((box.y + box.h*row/6)*s);
          if (x < 0 || y < 0 || x >= from.w || y >= from.h) continue;
          points.push([x, y]);
          values.push(from.gray[y*from.w+x]);
        }
      }
      const reference = box.template || values;
      if (points.length < 16 || points.length !== reference.length ||
          Math.max(...reference)-Math.min(...reference) < 12) continue;
      let best = Infinity, dx = 0, dy = 0;
      for (let y = -6; y <= 6; y++) {
        for (let x = -6; x <= 6; x++) {
          let cost = 0;
          for (let i = 0; i < points.length; i++) {
            const px = points[i][0]+x, py = points[i][1]+y;
            cost += px < 0 || py < 0 || px >= to.w || py >= to.h ? 255 :
              Math.abs(reference[i]-to.gray[py*to.w+px]);
          }
          cost = cost/points.length + 0.12*(Math.abs(x)+Math.abs(y));
          if (cost < best) {best = cost; dx = x; dy = y;}
        }
      }
      if (best < 15) moved.push({...box, template:reference, x:box.x+dx/s, y:box.y+dy/s});
    }
    return moved;
  }

  apply(faces, anchor) {
    const index = this.frames.indexOf(anchor);
    this.boxes = index < 0 ? [] : faces;
    for (let i = index+1; this.boxes.length && i < this.frames.length; i++) {
      this.boxes = this.move(this.boxes, this.frames[i-1], this.frames[i]);
    }
  }
}
