import React, { useEffect, useRef } from 'react';

// A decorative WebGL surface; the CSS background remains visible if WebGL is unavailable.
export function ShaderBackground() {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const gl = canvas.getContext('webgl', { alpha: false, antialias: false });
    if (!gl) return;
    const vertex = `attribute vec2 position; void main() { gl_Position = vec4(position, 0., 1.); }`;
    const fragment = `precision mediump float;
      uniform vec2 resolution; uniform float time;
      void main() {
        vec2 uv = (gl_FragCoord.xy - .5 * resolution) / min(resolution.x, resolution.y);
        float t = time * .13;
        vec2 p = uv;
        for (int i = 1; i < 5; i++) {
          float f = float(i);
          p.x += .13 / f * sin(f * 3.0 * p.y + t + f);
          p.y += .13 / f * cos(f * 3.0 * p.x - t + f);
        }
        float glow = exp(-5.0 * length(p - vec2(.18 * sin(t), .08)));
        float bands = .5 + .5 * sin(8.0 * length(p) - t * 2.0 + 2.0 * p.x);
        vec3 dark = vec3(.025, .12, .10);
        vec3 green = vec3(.13, .36, .23);
        vec3 lime = vec3(.76, .91, .43);
        vec3 color = mix(dark, green, clamp(glow * 1.5 + bands * .10, 0., 1.));
        color += lime * pow(glow, 3.0) * .45;
        gl_FragColor = vec4(color, 1.);
      }`;
    const compile = (type, source) => {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) { gl.deleteShader(shader); return null; }
      return shader;
    };
    const vs = compile(gl.VERTEX_SHADER, vertex);
    const fs = compile(gl.FRAGMENT_SHADER, fragment);
    if (!vs || !fs) { if (vs) gl.deleteShader(vs); if (fs) gl.deleteShader(fs); return; }
    const program = gl.createProgram();
    gl.attachShader(program, vs); gl.attachShader(program, fs); gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) { gl.deleteProgram(program); gl.deleteShader(vs); gl.deleteShader(fs); return; }
    gl.useProgram(program);
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, 1,1]), gl.STATIC_DRAW);
    const position = gl.getAttribLocation(program, 'position');
    gl.enableVertexAttribArray(position); gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
    const resolution = gl.getUniformLocation(program, 'resolution');
    const time = gl.getUniformLocation(program, 'time');
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let frame;
    const render = (now = 0) => {
      const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
      const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
      const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
      if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
      gl.viewport(0, 0, width, height);
      gl.uniform2f(resolution, width, height); gl.uniform1f(time, reducedMotion.matches ? 0 : now * .001);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      if (!reducedMotion.matches && !document.hidden) frame = requestAnimationFrame(render);
    };
    const restart = () => { cancelAnimationFrame(frame); render(); };
    const resize = new ResizeObserver(restart); resize.observe(canvas);
    reducedMotion.addEventListener('change', restart);
    document.addEventListener('visibilitychange', restart);
    render();
    return () => { cancelAnimationFrame(frame); resize.disconnect(); reducedMotion.removeEventListener('change', restart); document.removeEventListener('visibilitychange', restart); gl.deleteBuffer(buffer); gl.deleteProgram(program); gl.deleteShader(vs); gl.deleteShader(fs); };
  }, []);

  return <canvas ref={canvasRef} className="shader-canvas" aria-hidden="true" />;
}
