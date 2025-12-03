# Guia de Integração - API de Registro de Consultas

Este documento explica como integrar o sistema de transcrição de consultas médicas em seu site.

## Visão Geral

O sistema permite:
1. Gravar áudio de consultas médicas diretamente do navegador
2. Transcrever automaticamente com identificação de falantes
3. Gerar resumo médico estruturado ao final
4. Exibir Picture-in-Picture automático quando usuário muda de aba

---

## Pré-requisitos

1. **API Key**: Solicite sua chave de API ao administrador
2. **HTTPS**: Seu site deve usar HTTPS (necessário para acesso ao microfone)
3. **Navegador**: Chrome 116+ ou Edge 116+ (para PiP automático)

---

## Opção 1: Usando o SDK JavaScript (Recomendado)

### 1. Incluir o SDK

```html
<script src="https://SEU_DOMINIO_REPLIT/static/sdk/consulta-sdk.js"></script>
```

### 2. Inicializar o SDK

```javascript
const consulta = new ConsultaSDK({
    // Obrigatório
    apiKey: 'SUA_API_KEY',
    
    // Opcional - callbacks
    onSummary: (resumo, dados) => {
        console.log('Resumo médico:', resumo);
        console.log('Duração:', dados.duration_seconds, 'segundos');
        // Exiba o resumo para o usuário ou salve em seu sistema
    },
    
    onError: (error) => {
        console.error('Erro:', error.message);
        // Trate erros (ex: mostrar alerta)
    },
    
    onStatusChange: (status, message) => {
        // status: 'starting', 'recording', 'processing', 'completed', 'error'
        console.log(`Status: ${status} - ${message}`);
        // Atualize sua UI conforme o status
    },
    
    onChunkProcessed: (result) => {
        // Chamado a cada 30 segundos quando um chunk é processado
        console.log('Chunks processados:', result.segments_count);
    },
    
    // Opcional - personalização do PiP
    pipBackgroundColor: 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
    pipTextColor: '#ffffff',
    pipDotColor: '#ff4444'
});
```

### 3. Controlar a Gravação

```javascript
// Botão de iniciar
document.getElementById('btnIniciar').addEventListener('click', async () => {
    const sucesso = await consulta.start();
    if (sucesso) {
        // Gravação iniciada - atualize sua UI
    }
});

// Botão de encerrar
document.getElementById('btnEncerrar').addEventListener('click', async () => {
    const resultado = await consulta.stop();
    if (resultado) {
        // resultado.summary contém o resumo médico
        // resultado.duration_seconds contém a duração
    }
});
```

### 4. Verificar Status

```javascript
const status = consulta.getStatus();
console.log({
    isRecording: status.isRecording,
    elapsedSeconds: status.elapsedSeconds,
    pendingChunks: status.pendingChunks,
    pipSupported: status.pipSupported
});
```

---

## Opção 2: Integração Direta via API REST

Se preferir implementar sua própria lógica de gravação, use a API diretamente:

### Endpoints

| Método | Endpoint | Descrição |
|--------|----------|-----------|
| POST | `/external/session` | Criar nova sessão |
| POST | `/external/session/{id}/chunk` | Enviar chunk de áudio (multipart) |
| POST | `/external/session/{id}/chunk/json` | Enviar chunk de áudio (JSON/base64) - **Recomendado** |
| POST | `/external/session/{id}/finalize` | Finalizar e obter resumo |

### Autenticação

Todas as requisições devem incluir o header:
```
Authorization: Bearer SUA_API_KEY
```

### 1. Criar Sessão

```javascript
const response = await fetch('https://SEU_DOMINIO/external/session', {
    method: 'POST',
    headers: {
        'Authorization': 'Bearer SUA_API_KEY'
    }
});

const { session_id } = await response.json();
// Guarde o session_id para usar nos próximos requests
```

**Resposta:**
```json
{
    "session_id": "uuid-da-sessao",
    "status": "created"
}
```

### 2. Enviar Chunks de Áudio (JSON/Base64 - Recomendado)

Capture áudio com MediaRecorder e envie a cada ~30 segundos usando JSON com base64:

```javascript
// Configurar MediaRecorder
const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
const recorder = new MediaRecorder(stream, { mimeType: 'audio/webm;codecs=opus' });

let chunks = [];
let chunkIndex = 0;
let startTime = Date.now();

// Converter blob para base64
async function blobToBase64(blob) {
    return new Promise((resolve) => {
        const reader = new FileReader();
        reader.onloadend = () => resolve(reader.result.split(',')[1]);
        reader.readAsDataURL(blob);
    });
}

recorder.ondataavailable = (e) => {
    if (e.data.size > 0) chunks.push(e.data);
};

recorder.onstop = async () => {
    const blob = new Blob(chunks, { type: 'audio/webm' });
    const audioBase64 = await blobToBase64(blob);
    
    await fetch(`https://SEU_DOMINIO/external/session/${session_id}/chunk/json`, {
        method: 'POST',
        headers: {
            'Authorization': 'Bearer SUA_API_KEY',
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({
            audio_base64: audioBase64,
            chunk_index: chunkIndex,
            start_global_seconds: (Date.now() - startTime) / 1000,
            filename: `chunk_${chunkIndex}.webm`
        })
    });
    
    chunks = [];
    chunkIndex++;
};

// Iniciar gravação e parar a cada 30 segundos
recorder.start();
setInterval(() => {
    if (recorder.state === 'recording') {
        recorder.stop();
        recorder.start();
    }
}, 30000);
```

**Request Body:**
```json
{
    "audio_base64": "SGVsbG8gV29ybGQ=...",
    "chunk_index": 0,
    "start_global_seconds": 0.0,
    "filename": "chunk_0.webm"
}
```

**Resposta:**
```json
{
    "session_id": "uuid-da-sessao",
    "chunk_index": 0,
    "status": "processed",
    "segments_count": 5
}
```

> **Nota**: O endpoint JSON (`/chunk/json`) é mais fácil de integrar que o multipart (`/chunk`) pois não requer FormData. O SDK usa o endpoint JSON automaticamente.

### 3. Finalizar e Obter Resumo

```javascript
const response = await fetch(`https://SEU_DOMINIO/external/session/${session_id}/finalize`, {
    method: 'POST',
    headers: {
        'Authorization': 'Bearer SUA_API_KEY'
    }
});

const resultado = await response.json();
console.log(resultado.summary);  // Resumo médico em Markdown
```

**Resposta:**
```json
{
    "session_id": "uuid-da-sessao",
    "status": "completed",
    "summary": "## Queixa e Duração:\nDor de cabeça, 3 dias...",
    "duration_seconds": 185.5
}
```

---

## Picture-in-Picture (PiP)

### Como Funciona

Quando o usuário está gravando e muda para outra aba, uma mini janela aparece automaticamente mostrando:
- Indicador de gravação (bolinha vermelha pulsando)
- Timer com tempo decorrido

### Requisitos para PiP Automático

1. **Navegador**: Chrome/Edge 116 ou superior
2. **Permissão**: Na primeira vez, o navegador pode pedir permissão
3. **Microfone ativo**: O PiP só aparece se estiver gravando

### Implementando PiP Manualmente (sem SDK)

Se você não usar o SDK, implemente o PiP manualmente usando a Media Session API:

```javascript
// Registrar handler para PiP automático
if ('mediaSession' in navigator) {
    navigator.mediaSession.setActionHandler('enterpictureinpicture', async () => {
        if (isRecording) {
            await openPictureInPicture();
        }
    });
}

// Função para abrir PiP
async function openPictureInPicture() {
    if (!('documentPictureInPicture' in window)) return;
    
    const pipWindow = await window.documentPictureInPicture.requestWindow({
        width: 320,
        height: 180
    });
    
    // Adicionar conteúdo ao PiP
    pipWindow.document.body.innerHTML = `
        <div style="
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            height: 100vh;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
        ">
            <div style="display: flex; align-items: center; gap: 8px;">
                <div style="
                    width: 12px;
                    height: 12px;
                    background: #ff4444;
                    border-radius: 50%;
                    animation: pulse 1.5s infinite;
                "></div>
                <span>Registrando...</span>
            </div>
            <div id="timer" style="font-size: 2rem; font-weight: bold;">00:00</div>
        </div>
    `;
    
    // Atualizar timer
    setInterval(() => {
        pipWindow.document.getElementById('timer').textContent = formatTime(elapsedSeconds);
    }, 1000);
}
```

---

## Tratamento de Erros

### Erros Comuns

| Código | Erro | Solução |
|--------|------|---------|
| 401 | API Key inválida | Verifique se a chave está correta |
| 403 | Sessão não pertence a este parceiro | Use a sessão correta |
| 404 | Sessão não encontrada | Crie uma nova sessão |
| 413 | Arquivo muito grande | Limite: 20MB por chunk |

### Retry Automático

O SDK implementa retry automático para chunks que falharem. Se você usar a API direta, implemente retry:

```javascript
async function sendWithRetry(url, options, maxRetries = 3) {
    for (let i = 0; i < maxRetries; i++) {
        try {
            const response = await fetch(url, options);
            if (response.ok) return response;
        } catch (error) {
            if (i === maxRetries - 1) throw error;
            await new Promise(r => setTimeout(r, 2000));
        }
    }
}
```

---

## Exemplo Completo

```html
<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <title>Sistema de Consultas</title>
    <script src="https://SEU_DOMINIO_REPLIT/static/sdk/consulta-sdk.js"></script>
</head>
<body>
    <h1>Registro de Consulta</h1>
    
    <div id="status">Pronto para iniciar</div>
    <div id="timer" style="display: none;">00:00</div>
    
    <button id="btnIniciar">Iniciar Consulta</button>
    <button id="btnEncerrar" disabled>Encerrar Consulta</button>
    
    <div id="resumo" style="display: none;">
        <h2>Resumo Médico</h2>
        <pre id="resumoConteudo"></pre>
    </div>

    <script>
        const consulta = new ConsultaSDK({
            apiKey: 'SUA_API_KEY',
            
            onSummary: (resumo) => {
                document.getElementById('resumo').style.display = 'block';
                document.getElementById('resumoConteudo').textContent = resumo;
            },
            
            onError: (error) => {
                alert('Erro: ' + error.message);
            },
            
            onStatusChange: (status, message) => {
                document.getElementById('status').textContent = message;
                
                if (status === 'recording') {
                    document.getElementById('timer').style.display = 'block';
                    document.getElementById('timer').textContent = message;
                }
            }
        });

        document.getElementById('btnIniciar').addEventListener('click', async () => {
            const sucesso = await consulta.start();
            if (sucesso) {
                document.getElementById('btnIniciar').disabled = true;
                document.getElementById('btnEncerrar').disabled = false;
            }
        });

        document.getElementById('btnEncerrar').addEventListener('click', async () => {
            document.getElementById('btnEncerrar').disabled = true;
            await consulta.stop();
            document.getElementById('btnIniciar').disabled = false;
            document.getElementById('timer').style.display = 'none';
        });
    </script>
</body>
</html>
```

---

## Configuração da API Key

Para configurar parceiros, o administrador deve definir a variável de ambiente:

```
PARTNER_API_KEYS=nome_parceiro:chave_secreta,outro_parceiro:outra_chave
```

Exemplo:
```
PARTNER_API_KEYS=clinica_abc:sk_live_abc123xyz,hospital_xyz:sk_live_xyz789
```

---

## Suporte

Em caso de dúvidas ou problemas:
1. Verifique o console do navegador para erros
2. Confirme que está usando HTTPS
3. Teste com Chrome/Edge atualizado
4. Entre em contato com o administrador do sistema
