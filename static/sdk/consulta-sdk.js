/**
 * ConsultaSDK - SDK para integração com API de Transcrição de Consultas Médicas
 * 
 * Este SDK permite que sites externos integrem a funcionalidade de gravação
 * e transcrição de consultas médicas com suporte a Picture-in-Picture.
 * 
 * @version 1.0.0
 */

(function(global) {
    'use strict';

    const SDK_VERSION = '1.0.0';
    const CHUNK_DURATION_MS = 30000;
    const MAX_RETRIES = 3;
    const RETRY_DELAY_MS = 2000;

    class ConsultaSDK {
        constructor(options = {}) {
            if (!options.apiKey) {
                throw new Error('ConsultaSDK: apiKey is required');
            }

            this.apiKey = options.apiKey;
            this.baseUrl = options.baseUrl || this._detectBaseUrl();
            this.language = options.language || 'pt';

            this.onSummary = options.onSummary || (() => {});
            this.onError = options.onError || ((error) => console.error('ConsultaSDK Error:', error));
            this.onStatusChange = options.onStatusChange || (() => {});
            this.onChunkProcessed = options.onChunkProcessed || (() => {});

            this.pipTheme = {
                backgroundColor: options.pipBackgroundColor || 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
                textColor: options.pipTextColor || '#ffffff',
                dotColor: options.pipDotColor || '#ff4444',
                ...options.pipTheme
            };

            this.sessionId = null;
            this.isRecording = false;
            this.audioStream = null;
            this.mediaRecorder = null;
            this.chunkIndex = 0;
            this.recordingStartTime = null;
            this.timerInterval = null;
            this.elapsedSeconds = 0;

            this.pendingChunks = [];
            this.processingQueue = false;

            this.pipWindow = null;
            this.pipSupported = 'documentPictureInPicture' in window;

            this._setupMediaSession();

            console.log(`ConsultaSDK v${SDK_VERSION} initialized`);
        }

        _detectBaseUrl() {
            const scripts = document.getElementsByTagName('script');
            for (let script of scripts) {
                if (script.src && script.src.includes('consulta-sdk.js')) {
                    const url = new URL(script.src);
                    return `${url.protocol}//${url.host}`;
                }
            }
            return '';
        }

        _setupMediaSession() {
            if (!('mediaSession' in navigator) || !this.pipSupported) {
                return;
            }

            try {
                navigator.mediaSession.setActionHandler('enterpictureinpicture', async () => {
                    if (this.isRecording && !this.pipWindow) {
                        await this._openPictureInPicture();
                    }
                });
            } catch (error) {
                console.log('Media Session PiP handler not supported:', error.message);
            }
        }

        _clearMediaSession() {
            if (!('mediaSession' in navigator)) return;

            try {
                navigator.mediaSession.setActionHandler('enterpictureinpicture', null);
            } catch (error) {
            }
        }

        async _openPictureInPicture() {
            if (!this.pipSupported || this.pipWindow) return;

            try {
                this.pipWindow = await window.documentPictureInPicture.requestWindow({
                    width: 320,
                    height: 180
                });

                const pipDoc = this.pipWindow.document;

                const style = pipDoc.createElement('style');
                style.textContent = `
                    * { margin: 0; padding: 0; box-sizing: border-box; }
                    body {
                        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
                        background: ${this.pipTheme.backgroundColor};
                        color: ${this.pipTheme.textColor};
                        height: 100vh;
                        display: flex;
                        flex-direction: column;
                        align-items: center;
                        justify-content: center;
                        gap: 12px;
                        padding: 16px;
                        overflow: hidden;
                    }
                    .pip-status {
                        display: flex;
                        align-items: center;
                        gap: 8px;
                        font-size: 0.9rem;
                    }
                    .pip-recording-dot {
                        width: 12px;
                        height: 12px;
                        background: ${this.pipTheme.dotColor};
                        border-radius: 50%;
                        animation: pulse 1.5s ease-in-out infinite;
                    }
                    @keyframes pulse {
                        0%, 100% { opacity: 1; transform: scale(1); }
                        50% { opacity: 0.5; transform: scale(0.9); }
                    }
                    .pip-timer {
                        font-size: 2.2rem;
                        font-weight: bold;
                        text-shadow: 0 2px 4px rgba(0,0,0,0.3);
                    }
                    .pip-info {
                        font-size: 0.7rem;
                        color: rgba(255,255,255,0.7);
                        text-align: center;
                    }
                `;
                pipDoc.head.appendChild(style);

                const content = pipDoc.createElement('div');
                content.className = 'pip-content';
                content.innerHTML = `
                    <div class="pip-status">
                        <div class="pip-recording-dot"></div>
                        <span>Registrando...</span>
                    </div>
                    <div id="pipTimerDisplay" class="pip-timer">${this._formatTime(this.elapsedSeconds)}</div>
                    <div class="pip-info">Consulta em andamento</div>
                `;
                pipDoc.body.appendChild(content);

                const pipTimerDisplay = pipDoc.getElementById('pipTimerDisplay');

                const pipTimerInterval = setInterval(() => {
                    if (pipTimerDisplay && this.isRecording) {
                        pipTimerDisplay.textContent = this._formatTime(this.elapsedSeconds);
                    }
                }, 500);

                this.pipWindow.addEventListener('pagehide', () => {
                    clearInterval(pipTimerInterval);
                    this.pipWindow = null;
                });

                console.log('PiP window opened');

            } catch (error) {
                console.error('Failed to open PiP:', error);
            }
        }

        _closePictureInPicture() {
            if (this.pipWindow) {
                try {
                    this.pipWindow.close();
                } catch (e) {}
                this.pipWindow = null;
            }
        }

        _formatTime(seconds) {
            const mins = Math.floor(seconds / 60);
            const secs = seconds % 60;
            return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
        }

        async _apiRequest(endpoint, options = {}) {
            const url = `${this.baseUrl}${endpoint}`;
            const headers = {
                'Authorization': `Bearer ${this.apiKey}`,
                ...options.headers
            };

            const response = await fetch(url, {
                ...options,
                headers
            });

            if (!response.ok) {
                const errorData = await response.json().catch(() => ({}));
                throw new Error(errorData.detail || `API error: ${response.status}`);
            }

            return response.json();
        }

        async _acquireMicrophone() {
            try {
                this.audioStream = await navigator.mediaDevices.getUserMedia({
                    audio: {
                        echoCancellation: true,
                        noiseSuppression: true,
                        autoGainControl: true,
                        channelCount: 1,
                        sampleRate: 16000
                    }
                });
                return true;
            } catch (error) {
                this.onError(new Error('Não foi possível acessar o microfone: ' + error.message));
                return false;
            }
        }

        _createMediaRecorder(capturedChunkIndex, capturedStartTime) {
            if (!this.audioStream) return null;

            const recorder = new MediaRecorder(this.audioStream, {
                mimeType: 'audio/webm;codecs=opus'
            });

            let chunks = [];
            const myChunkIndex = capturedChunkIndex;
            const myStartSeconds = capturedStartTime / 1000;

            recorder.ondataavailable = (event) => {
                if (event.data.size > 0) {
                    chunks.push(event.data);
                }
            };

            recorder.onerror = (event) => {
                console.error('MediaRecorder error:', event.error);
                this.onError(new Error('Erro no registro de áudio'));
            };

            recorder.onstop = () => {
                if (chunks.length > 0) {
                    const blob = new Blob(chunks, { type: 'audio/webm' });
                    
                    this.pendingChunks.push({
                        blob: blob,
                        index: myChunkIndex,
                        startGlobalSeconds: myStartSeconds,
                        retries: 0
                    });
                    
                    this._processQueue();
                }
                chunks = [];
            };

            return recorder;
        }

        _startNewChunkRecording() {
            if (!this.isRecording || !this.audioStream) return;

            const currentChunkIndex = this.chunkIndex;
            const currentStartTime = Date.now() - this.recordingStartTime;

            this.chunkIndex++;

            try {
                this.mediaRecorder = this._createMediaRecorder(currentChunkIndex, currentStartTime);

                if (this.mediaRecorder) {
                    this.mediaRecorder.start();

                    setTimeout(() => {
                        if (this.mediaRecorder && this.mediaRecorder.state === 'recording' && this.isRecording) {
                            try {
                                this.mediaRecorder.stop();
                                this._startNewChunkRecording();
                            } catch (e) {
                                console.error('Error stopping recorder:', e);
                            }
                        }
                    }, CHUNK_DURATION_MS);
                }
            } catch (e) {
                console.error('Error starting recorder:', e);
                this.onError(new Error('Erro ao iniciar registro'));
            }
        }

        async _blobToBase64(blob) {
            return new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onloadend = () => {
                    const base64 = reader.result.split(',')[1];
                    resolve(base64);
                };
                reader.onerror = reject;
                reader.readAsDataURL(blob);
            });
        }

        async _processQueue() {
            if (this.processingQueue || this.pendingChunks.length === 0) return;

            this.processingQueue = true;

            while (this.pendingChunks.length > 0) {
                const chunk = this.pendingChunks[0];

                try {
                    const audioBase64 = await this._blobToBase64(chunk.blob);
                    
                    const result = await this._apiRequest(`/external/session/${this.sessionId}/chunk/json`, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json'
                        },
                        body: JSON.stringify({
                            audio_base64: audioBase64,
                            chunk_index: chunk.index,
                            start_global_seconds: chunk.startGlobalSeconds,
                            filename: `chunk_${chunk.index}.webm`
                        })
                    });

                    this.pendingChunks.shift();
                    this.onChunkProcessed(result);

                } catch (error) {
                    chunk.retries++;
                    
                    if (chunk.retries >= MAX_RETRIES) {
                        console.error(`Chunk ${chunk.index} failed after ${MAX_RETRIES} retries`);
                        this.pendingChunks.shift();
                        this.onError(new Error(`Falha ao processar chunk ${chunk.index}`));
                    } else {
                        await new Promise(resolve => setTimeout(resolve, RETRY_DELAY_MS));
                    }
                }
            }

            this.processingQueue = false;
        }

        async _waitForPendingChunks(timeoutMs = 60000) {
            const startTime = Date.now();
            
            while (this.pendingChunks.length > 0 && (Date.now() - startTime) < timeoutMs) {
                await new Promise(resolve => setTimeout(resolve, 500));
            }

            return this.pendingChunks.length === 0;
        }

        async start() {
            if (this.isRecording) {
                console.warn('Already recording');
                return false;
            }

            try {
                this.onStatusChange('starting', 'Iniciando consulta...');

                const micSuccess = await this._acquireMicrophone();
                if (!micSuccess) {
                    return false;
                }

                const sessionData = await this._apiRequest('/external/session', {
                    method: 'POST'
                });

                this.sessionId = sessionData.session_id;
                this.isRecording = true;
                this.chunkIndex = 0;
                this.pendingChunks = [];
                this.processingQueue = false;
                this.recordingStartTime = Date.now();
                this.elapsedSeconds = 0;

                this.timerInterval = setInterval(() => {
                    this.elapsedSeconds = Math.floor((Date.now() - this.recordingStartTime) / 1000);
                    this.onStatusChange('recording', this._formatTime(this.elapsedSeconds));
                }, 1000);

                this._startNewChunkRecording();

                this._setupMediaSession();

                this.onStatusChange('recording', '00:00');

                console.log(`ConsultaSDK: Recording started, session: ${this.sessionId}`);
                return true;

            } catch (error) {
                this.onError(error);
                this.onStatusChange('error', error.message);
                return false;
            }
        }

        async stop() {
            if (!this.isRecording) {
                console.warn('Not recording');
                return null;
            }

            try {
                this.onStatusChange('processing', 'Finalizando consulta...');

                this.isRecording = false;
                clearInterval(this.timerInterval);

                if (this.mediaRecorder && this.mediaRecorder.state === 'recording') {
                    this.mediaRecorder.stop();
                }

                if (this.audioStream) {
                    this.audioStream.getTracks().forEach(track => track.stop());
                    this.audioStream = null;
                }

                this._closePictureInPicture();
                this._clearMediaSession();

                this.onStatusChange('processing', 'Processando áudio...');
                await this._waitForPendingChunks();

                this.onStatusChange('processing', 'Gerando resumo médico...');
                const result = await this._apiRequest(`/external/session/${this.sessionId}/finalize`, {
                    method: 'POST'
                });

                this.onStatusChange('completed', 'Consulta finalizada');
                this.onSummary(result.summary, result);

                console.log(`ConsultaSDK: Recording stopped, duration: ${result.duration_seconds}s`);

                this.sessionId = null;
                return result;

            } catch (error) {
                this.onError(error);
                this.onStatusChange('error', error.message);
                return null;
            }
        }

        getStatus() {
            return {
                isRecording: this.isRecording,
                sessionId: this.sessionId,
                elapsedSeconds: this.elapsedSeconds,
                pendingChunks: this.pendingChunks.length,
                pipSupported: this.pipSupported,
                pipOpen: !!this.pipWindow
            };
        }

        getVersion() {
            return SDK_VERSION;
        }
    }

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = ConsultaSDK;
    } else {
        global.ConsultaSDK = ConsultaSDK;
    }

})(typeof window !== 'undefined' ? window : this);
