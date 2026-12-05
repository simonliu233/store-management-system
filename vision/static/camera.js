"use strict";
(() => {
  const byId = id => document.getElementById(id);
  const config = JSON.parse(byId("camera-config").textContent);
  const video = byId("sourceVideo"), canvas = byId("preview"), ctx = canvas.getContext("2d");
  const raw = document.createElement("canvas"), rawCtx = raw.getContext("2d");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let devicePreview = null, previewTimer = null, previewController = null, previewSequence = "";
  let media = null, input = null, frames = null, filePreview = null, overlay = null, running = false, generation = 0;
  let streamId = "", frameIndex = 0, result = null, settings = null;
  let frameTimer = null, renderId = null, processing = Promise.resolve(), fileMode = false, fileTime = 0, completed = 0, completions = [];

  function status(message, error = false) {
    byId("status").textContent = message;
    byId("status").classList.toggle("error", error);
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {...options, headers: {"X-CSRFToken": csrf, Accept: "application/json", ...options.headers}});
    let body;
    try { body = await response.json(); } catch { throw new Error("伺服器未回傳有效資料，請重新登入。"); }
    if (!response.ok) throw Object.assign(new Error(body.error || body.description || "操作失敗，請重新整理後再試。"), {retryWrite: body.retry_write === true});
    return body;
  }
  function showCounts(data) {
    if (config.mode !== "flow") return;
    byId("forward").textContent = data.left_to_right;
    byId("backward").textContent = data.right_to_left;
    byId("forwardLabel").textContent = data.forward_label;
    byId("backwardLabel").textContent = data.backward_label;
    byId("sessionCounts").textContent = (data.session_left_to_right || 0) + " / " + (data.session_right_to_left || 0);
    settings = data;
  }
  function draw() {
    if (devicePreview) ctx.drawImage(devicePreview, 0, 0, canvas.width, canvas.height);
    else if (filePreview) ctx.drawImage(filePreview, 0, 0, canvas.width, canvas.height);
    else if (video.readyState >= 2 && canvas.width) ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const geometry = settings || result;
    if (config.mode === "flow" && geometry) {
      const horizontal = geometry.axis === "y", position = geometry.line_position, band = geometry.dead_band;
      const dimension = horizontal ? canvas.height : canvas.width;
      const transverse = horizontal ? canvas.width : canvas.height;
      const start = (geometry.roi_start || 0) * transverse, end = (geometry.roi_end ?? 1) * transverse;
      ctx.fillStyle = "rgba(104,223,192,.15)";
      if (horizontal) ctx.fillRect(start, (position-band)*dimension, end-start, 2*band*dimension);
      else ctx.fillRect((position-band)*dimension, start, 2*band*dimension, end-start);
      ctx.strokeStyle = "#68dfc0"; ctx.lineWidth = 3; ctx.beginPath();
      if (horizontal) {ctx.moveTo(start, position*dimension); ctx.lineTo(end, position*dimension);}
      else {ctx.moveTo(position*dimension, start); ctx.lineTo(position*dimension, end);}
      ctx.stroke();
    }
    if (running && overlay && video.readyState >= 2) overlay.sample(video, canvas.width, canvas.height);
    for (const box of (overlay?.boxes || result?.boxes || result?.faces || [])) {
      ctx.strokeStyle = config.mode === "flow" ? "#68dfc0" : "#ffcc75";
      ctx.lineWidth = 2; ctx.strokeRect(box.x, box.y, box.w, box.h);
      const label = config.mode === "flow" ? "ID " + box.id : box.name + (box.name === "Unknown" ? "" : " · 相似分數 " + box.similarity.toFixed(2));
      ctx.font = "16px sans-serif";
      const textWidth = ctx.measureText(label).width;
      const textY = Math.max(22, box.y);
      ctx.fillStyle = "rgba(5,15,25,.85)"; ctx.fillRect(box.x, textY-22, textWidth+12, 24);
      ctx.fillStyle = "#fff"; ctx.fillText(label, box.x+5, textY-4);
      if (config.mode === "flow") {
        ctx.beginPath();ctx.arc(box.x+box.w/2, box.y+box.h, 4, 0, Math.PI*2);ctx.fillStyle="#ffcc75";ctx.fill();
      }
    }
    if (running) renderId = requestAnimationFrame(draw);
  }
  function clearDevicePreview() {
    devicePreview?.close();
    devicePreview = result = null;
    previewSequence = "";
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  async function refreshPreview(token) {
    if (!running || token !== generation) return;
    try {
      const query = new URLSearchParams({stream_id: streamId, after: previewSequence});
      const response = await fetch(config.preview + "?" + query, {
        cache: "no-store", signal: previewController.signal, headers: {Accept: "application/json"},
      });
      if (!running || token !== generation || response.status === 204) return;
      if (response.status === 401 || response.status === 403) {
        void stop("門店會話已失效，請重新登入。");
        return;
      }
      if (!response.ok) {
        clearDevicePreview();
        return;
      }
      const image = await createImageBitmap(await response.blob());
      if (!running || token !== generation) {
        image.close();
        return;
      }
      if (canvas.width !== image.width || canvas.height !== image.height) {
        canvas.width = image.width;
        canvas.height = image.height;
        result = null;
      }
      devicePreview?.close();
      devicePreview = image;
      previewSequence = response.headers.get("X-Frame-Sequence") || "";
    } catch {
      if (running && token === generation) clearDevicePreview();
    } finally {
      if (running && token === generation) previewTimer = setTimeout(() => refreshPreview(token), 50);
    }
  }

  function dimensions(width, height) {
    const scale = Math.min(1, 960 / width, 960 / height);
    canvas.width = raw.width = Math.max(1, Math.round(width * scale));
    canvas.height = raw.height = Math.max(1, Math.round(height * scale));
  }

  async function stop(message = "已停止分析。") {
    running = false; generation++;
    clearTimeout(frameTimer); cancelAnimationFrame(renderId);
    clearTimeout(previewTimer);
    previewController?.abort();
    if (config.deviceCamera) clearDevicePreview();
    if (media) {media.getTracks().forEach(track=>track.stop());media=null;}
    video.pause();
    byId("stopCamera").disabled = true;
    await processing.catch(()=>{});
    if (streamId && config.mode === "flow") {
      const body = new FormData();body.append("stream_id",streamId);
      try {
        const reply = await api(config.stop,{method:"POST",body});
        if (reply.pending_write) message = "分析已停止，SQLite 恢復後會補寫待存紀錄。";
      } catch (error) {message = error.message;}
    }
    video.srcObject = null;
    if (frames) await frames.return();
    input?.dispose();
    input = frames = overlay = filePreview = null;
    byId("startCamera").disabled = false;
    byId("videoFile").disabled = false;
    streamId="";
    if (config.deviceCamera) {
      devicePreview = result = null;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }
    status(message);
  }
  async function openFile(file) {
    if (!window.VideoDecoder) throw new Error("逐幀回放需要支援 WebCodecs 的瀏覽器，請用 Chrome 或 Edge 開啟本機網站。");
    const {Input, BlobSource, MP4, MATROSKA, WEBM, QTFF, OGG, AVI, CanvasSink} = Mediabunny;
    input = new Input({formats: [MP4, MATROSKA, WEBM, QTFF, OGG, AVI].filter(Boolean), source: new BlobSource(file)});
    const track = await input.getPrimaryVideoTrack();
    if (!track || !await track.canDecode()) throw new Error("瀏覽器無法逐幀解碼此影片，請選擇支援的 MP4 或 WebM。");
    dimensions(track.displayWidth, track.displayHeight);
    frames = new CanvasSink(track, {width: raw.width, height: raw.height, fit: "contain", poolSize: 1}).canvases();
  }

  function metrics(started) {
    const now = performance.now();
    completed++;
    completions.push(now);
    if (completions.length > 12) completions.shift();
    const span = now - completions[0];
    const fps = span > 0 ? ((completions.length-1)*1000/span).toFixed(1) : "—";
    return `實際分析 ${fps} FPS · 單幀延遲 ${Math.round(now-started)} ms · 已分析 ${completed} 幀`;
  }

  async function submitFrame(body, token) {
    while (running && token === generation) {
      try {return await api(config.endpoint,{method:"POST",body});}
      catch (error) {
        if (!error.retryWrite) throw error;
        status(error.message, true);
        await new Promise(resolve => setTimeout(resolve, 750));
      }
    }
  }

  async function runFrame(token) {
    if (!running || token !== generation) return;
    const started = performance.now();
    try {
      const body = new FormData();
      let anchor = null;
      if (fileMode) {
        const next = await frames.next();
        if (!running || token !== generation) return;
        if (next.done) {
          setTimeout(() => stop("影片分析完成，共 " + completed + " 幀。"), 0);
          return;
        }
        filePreview = next.value.canvas;
        fileTime = next.value.timestamp;
        result = null;
      }
      if (!config.deviceCamera) {
        rawCtx.drawImage(fileMode ? filePreview : video, 0, 0, raw.width, raw.height);
        if (overlay) anchor = overlay.sample(raw, raw.width, raw.height, true);
        const blob = await new Promise(resolve => raw.toBlob(resolve, "image/jpeg", 0.9));
        if (!blob) throw new Error("無法擷取影格。");
        body.append("image", blob, "frame.jpg");
      }
      body.append("stream_id",streamId);
      body.append("frame_index",String(++frameIndex));
      body.append("source",fileMode ? "video" : "camera");
      if (fileMode) body.append("media_time",String(fileTime));
      const data = await submitFrame(body, token);
      if (!running || token !== generation) return;
      if (data.collection_only) {
        if (config.deviceCamera) clearDevicePreview();
        result = null;
        if (fileMode) completed++;
        status("中央暫未連線，裝置仍在保存觀測事件。");
      } else if (!data.waiting_for_frame) {
        result = data;
        if (overlay) overlay.apply(data.faces, anchor);
        const timing = metrics(started);
        if (config.mode === "flow") {
          showCounts(data);
          byId("details").textContent = `追蹤 ${data.active_tracks} 人 · ${timing} · 本次累計 正向 ${data.session_left_to_right}／反向 ${data.session_right_to_left}`;
        } else {
          const faces = data.faces.map(f => [f.name, f.age+" 歲", f.gender, f.emotion].join(" · ")).join("；");
          byId("details").textContent = timing + " · 已載入 " + data.gallery_size + " 個人臉特徵 · " + (faces || "未偵測到人臉。") +
            (data.gallery_warnings.length ? " · 略過 " + data.gallery_warnings.length + " 張無法編碼的照片。" : "") +
            (data.emotion_available ? "" : " · 情緒模型未啟用。");
        }
        status(fileMode ? "逐幀分析中 · 影片時間 " + fileTime.toFixed(2) + " 秒" : "攝影機分析中");
      }
      const delay = 1000 / Number(byId("targetFps").value) - (performance.now()-started);
      frameTimer = setTimeout(scheduleFrame, Math.max(0, delay));
    } catch (error) {
      if (running && token === generation) setTimeout(async () => {await stop(); status(error.message, true);}, 0);
    }
  }
  function scheduleFrame() {const token=generation;processing=runFrame(token);}
  async function start(file=null) {
    await stop();
    try {
      status("正在啟動；首次載入模型可能需等待一段時間。");
      byId("startCamera").disabled=true;byId("videoFile").disabled=true;
      fileMode=Boolean(file);fileTime=0;frameIndex=0;result=null;completed=0;completions=[];
      byId("details").textContent = "等待第一個分析結果。";
      streamId=crypto.randomUUID ? crypto.randomUUID() : String(Date.now())+Math.random();
      if (config.deviceCamera) {
        const body = new FormData();
        body.append("stream_id",streamId);
        await api(config.start,{method:"POST",body});
        previewController = new AbortController();
        running = true;
        generation += 1;
        byId("stopCamera").disabled = false;
        refreshPreview(generation);
        draw();
        scheduleFrame();
        return;
      }
      if(file) {
        await openFile(file);
      } else {
        if(!navigator.mediaDevices?.getUserMedia)throw new Error("請用本機 localhost 網址及支援攝影機的瀏覽器。");
        const device=byId("cameraSelect").value;
        media=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:1280},height:{ideal:720},...(device?{deviceId:{exact:device}}:{})},audio:false});
        video.srcObject=media;await video.play();
        const selected=byId("cameraSelect").value;
        const devices=await navigator.mediaDevices.enumerateDevices();
        byId("cameraSelect").replaceChildren(new Option("預設攝影機",""));
        devices.filter(d=>d.kind==="videoinput").forEach(d=>byId("cameraSelect").add(new Option(d.label||"攝影機",d.deviceId)));
        byId("cameraSelect").value=selected;
      }
      if (!file) {
        dimensions(video.videoWidth, video.videoHeight);
        if (config.mode === "face") overlay = new FaceOverlay();
      }
      running=true;generation++;
      byId("stopCamera").disabled=false;draw();scheduleFrame();
    } catch(error) {await stop();status(error.message,true);}
  }
  byId("startCamera").onclick=()=>start();
  byId("stopCamera").onclick=()=>stop();
  byId("videoFile").onchange=event=>{const file=event.target.files[0];if(file)start(file);event.target.value="";};
  if(config.mode==="flow") {
    api(config.stats).then(data=>{
      showCounts(data);byId("axis").value=data.axis;byId("linePosition").value=data.line_position*100;
      byId("deadBand").value=data.dead_band*100;byId("roiStart").value=data.roi_start*100;byId("roiEnd").value=data.roi_end*100;
      if (!running) draw();
    }).catch(error=>status(error.message,true));
    byId("flowSettings").onsubmit=async event=>{
      event.preventDefault();await stop();
      try {
        const data=await api(config.settings,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({
          axis:byId("axis").value,line_position:Number(byId("linePosition").value)/100,dead_band:Number(byId("deadBand").value)/100,
          roi_start:Number(byId("roiStart").value)/100,roi_end:Number(byId("roiEnd").value)/100})});
        result=null;showCounts(data);ctx.clearRect(0,0,canvas.width,canvas.height);draw();status("設定已儲存。請重新開始攝影機或選擇影片。");
      }catch(error){status(error.message,true);}
    };
    byId("resetCounts").onclick=async()=>{
      if(!confirm(config.connected ? "重設本次計數畫面？" : "清除今日所有人流計數及越線事件？"))return;
      await stop();try {showCounts(await api(config.reset,{method:"POST"}));status(config.connected ? "本次計數已重設。" : "今日計數已清除。");}
      catch(error){status(error.message,true);}
    };
  }
  window.addEventListener("pagehide",()=>{
    running=false;previewController?.abort();media?.getTracks().forEach(track=>track.stop());
    if(streamId&&config.mode==="flow") {
      const body=new FormData();body.append("stream_id",streamId);body.append("csrf_token",csrf);
      navigator.sendBeacon(config.stop,body);
    }
  });
})();
