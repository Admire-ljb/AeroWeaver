/**
 * useSocket.js
 * Socket.IO connection hook for WebSocket events.
 */
import { useEffect, useRef, useState, useCallback } from 'react'
import { io } from 'socket.io-client'

const SERVER_URL = window.location.protocol + '//' + window.location.host

function logEntryText(entry) {
  return typeof entry === 'object' ? entry.msg || entry.message || JSON.stringify(entry) : String(entry)
}

function isRobotSelectionLog(entry) {
  const level = typeof entry === 'object' ? String(entry.level || 'info').toLowerCase() : 'info'
  if (level === 'user' || level === 'chat') return false
  return /^选中机器人[:：]\s*UAV[_-]?\d+\b/i.test(logEntryText(entry).trim())
}

export function useSocket() {
  const socketRef = useRef(null)
  const [connected, setConnected] = useState(false)
  const [systemStatus, setSystemStatus] = useState({
    initialized: false,
    mode: 'manual',
    is_executing: false,
    ai_executing: false,
    executing_robots: [],
    current_robot: 'UAV_1',
  })
  const [worldState, setWorldState] = useState({ robots: {}, targets: [] })
  // skillCatalog: { robot_id: [skills] } -- each robot owns an independent skill catalog and execution history.
  const [skillCatalog, setSkillCatalog] = useState({})
  const [logs, setLogs] = useState([])
  const [lastSkillResult, setLastSkillResult] = useState(null)
  const [lastAiPlan, setLastAiPlan] = useState(null)
  const [lastAiReport, setLastAiReport] = useState(null)
  const [aiThinking, setAiThinking] = useState({ phase: 'idle', detail: '' })
  const [aiThoughts, setAiThoughts] = useState([])  // Structured reasoning trace.
  const [aiStream, setAiStream] = useState({ text: '', done: true })
  const [sensorCamera, setSensorCamera] = useState(null)
  const [sensorCameras, setSensorCameras] = useState({})
  const [sensorScene, setSensorScene] = useState(null)
  const [sensorLidar, setSensorLidar] = useState(null)
  const [cockpitOpen, setCockpitOpen] = useState(false)
  const [cockpitInitialView, setCockpitInitialView] = useState('front')
  const [chatHistory, setChatHistory] = useState([])
  const [agentMessages, setAgentMessages] = useState([])
  const [commLinks, setCommLinks] = useState([])
  const [commanderProgress, setCommanderProgress] = useState({
    mission_id: '',
    status: 'idle',
    world_step: 0,
    agents: [],
    metrics: [],
    latest_report: '',
  })

  useEffect(() => {
    const socket = io(SERVER_URL, {
      transports: ['websocket', 'polling'],
      reconnection: true,
      reconnectionAttempts: Infinity,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 5000,
      timeout: 10000,
    })
    socketRef.current = socket

    socket.on('connect', () => {
      setConnected(true)
      console.log('[Socket] connected:', socket.id)
    })
    socket.on('disconnect', (reason) => {
      setConnected(false)
      console.log('[Socket] disconnected:', reason)
      const now = Date.now()
      setLogs(prev => {
        const next = [...prev, { ts: now, level: 'warn', msg: '控制链路中断，正在自动重连...' }]
        return next.length > 2000 ? next.slice(-2000) : next
      })
    })
    socket.io.on('reconnect', () => {
      const now = Date.now()
      setLogs(prev => {
        const next = [...prev, { ts: now, level: 'success', msg: '控制链路已恢复。' }]
        return next.length > 2000 ? next.slice(-2000) : next
      })
    })

    socket.on('system_status', (data) => setSystemStatus(data))
    socket.on('world_state', (data) => setWorldState(data))
    socket.on('skill_catalog', (data) => setSkillCatalog(data))
    socket.on('skill_result', (data) => setLastSkillResult(data))
    socket.on('ai_plan_result', (data) => {
      setLastAiPlan(data)
      if (data?.ok === false) {
        const now = Date.now()
        const error = data.error || data.message || 'AI request failed'
        setChatHistory(prev => [
          ...prev,
          { role: 'assistant', content: error, intent: 'ERROR', ts: now },
        ])
        setLogs(prev => {
          const next = [...prev, { ts: now, level: 'error', msg: error }]
          return next.length > 2000 ? next.slice(-2000) : next
        })
      }
    })
    socket.on('ai_execution_report', (data) => setLastAiReport(data))
    socket.on('ai_thinking', (data) => {
      setAiThinking(data)
      // Clear reasoning trace when a new task starts.
      if (data.phase === 'planning') setAiThoughts([])
    })
    socket.on('ai_thought', (data) => {
      setAiThoughts(prev => {
        // Keep only the latest event for the same iteration.
        const filtered = prev.filter(t => t.iteration !== data.iteration)
        return [...filtered, data].sort((a, b) => a.iteration - b.iteration)
      })
    })
    socket.on('ai_stream', (data) => setAiStream(prev => {
      if (data.done) return { text: '', done: true }
      return { text: (prev.done ? '' : (prev.text || '')) + data.token, done: false }
    }))
    socket.on('sensor_camera', (data) => setSensorCamera(data))
    socket.on('sensor_cameras', (data) => setSensorCameras(data))
    socket.on('sensor_scene', (data) => setSensorScene(data))
    socket.on('sensor_lidar', (data) => setSensorLidar(data))
    socket.on('uav_comm_links', (data) => {
      setCommLinks(Array.isArray(data?.links) ? data.links : [])
    })
    socket.on('commander_progress', (data) => {
      if (data && typeof data === 'object') setCommanderProgress(data)
    })
    socket.on('uav_agent_snapshot', (data) => {
      const messages = Array.isArray(data?.messages)
        ? data.messages.filter(message => message?.id && message?.robot_id)
        : []
      setAgentMessages(messages.slice(-2000))
    })
    socket.on('uav_agent_message', (data) => {
      if (!data?.id || !data?.robot_id) return
      setAgentMessages(prev => {
        if (prev.some(message => message.id === data.id)) return prev
        return [...prev, data].slice(-2000)
      })
    })
    socket.on('ai_chat_reply', (data) => {
      if (data.ok && data.reply) {
        const now = Date.now()
        setChatHistory(prev => [
          ...prev,
          { role: 'assistant', content: data.reply, intent: data.intent, robot_id: data.robot_id, ts: now },
        ])
        setLogs(prev => {
          const next = [...prev, { ts: now, level: data.intent === 'RESULT' ? 'warn' : 'info', msg: data.reply }]
          return next.length > 2000 ? next.slice(-2000) : next
        })
      } else if (data?.ok === false) {
        const now = Date.now()
        const error = data.error || data.message || '请求未被服务端接受，请重试。'
        setChatHistory(prev => [
          ...prev,
          { role: 'assistant', content: error, intent: 'ERROR', robot_id: data.robot_id, ts: now },
        ])
        setLogs(prev => {
          const next = [...prev, { ts: now, level: 'error', msg: error }]
          return next.length > 2000 ? next.slice(-2000) : next
        })
      }
    })

    // New robots join dynamically; world_state already contains full details, so only auto-switch here.
    socket.on('robot_joined', (info) => {
      console.log('[Socket] robot_joined:', info)
      // If no robot is selected, or the current one is a placeholder, auto-select the new robot.
      setSystemStatus(prev => {
        if (!prev.current_robot || prev.current_robot === '') {
          return { ...prev, current_robot: info.robot_id }
        }
        return prev
      })
    })

    socket.on('log', (entry) => {
      if (isRobotSelectionLog(entry)) return
      setLogs(prev => {
        const next = [...prev, entry]
        return next.length > 2000 ? next.slice(-2000) : next
      })
    })

    return () => {
      socket.disconnect()
    }
  }, [])

  // Execute a skill in manual mode.
  const executeSkill = useCallback((robotId, skillName, parameters = {}) => {
    if (socketRef.current) {
      socketRef.current.emit('execute_skill', { robot_id: robotId, skill_name: skillName, parameters })
    }
  }, [])

  // Register or update a robot.
  const registerRobot = useCallback((robot) => {
    if (socketRef.current) {
      socketRef.current.emit('register_robot', robot)
    }
  }, [])

  // Select robot.
  const selectRobot = useCallback((robotId) => {
    if (socketRef.current) {
      socketRef.current.emit('select_robot', { robot_id: robotId })
    }
  }, [])

  // Switch mode.
  const setMode = useCallback((mode) => {
    if (socketRef.current) {
      socketRef.current.emit('set_mode', { mode })
    }
    // Also switch through REST API for reliability.
    fetch(`${SERVER_URL}/api/mode`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    })
      .then(r => r.json())
      .then(data => console.log('[Mode]', data))
      .catch(e => console.error('[Mode error]', e))
  }, [])

  // Submit AI task.
  const submitAiTask = useCallback((task, useTools = false) => {
    if (socketRef.current) {
      const now = Date.now()
      setAiStream({ text: '', done: true }) // Reset stream.
      setLogs(prev => {
        const next = [...prev, { ts: now, level: 'user', msg: `Mission input: ${task}` }]
        return next.length > 2000 ? next.slice(-2000) : next
      })
      socketRef.current.emit('ai_task', { task, use_tools: useTools })
    }
  }, [])

  // Stop execution.
  const stopExecution = useCallback(() => {
    if (socketRef.current) {
      socketRef.current.emit('stop_execution')
    }
  }, [])

  // Initialize system.
  const initSystem = useCallback(() => {
    fetch(`${SERVER_URL}/api/init`, { method: 'POST' })
      .then(r => r.json())
      .then(d => console.log('[Init]', d))
      .catch(e => console.error('[Init error]', e))
  }, [])

  // Open/close cockpit.
  const openCockpit = useCallback((view) => { setCockpitInitialView(view || 'front'); setCockpitOpen(true) }, [])
  const closeCockpit = useCallback(() => setCockpitOpen(false), [])

  // AI chat.
  const sendChat = useCallback((
    message,
    interactionMode = 'auto',
    displayMessage = message,
    robotId = 'COMMANDER',
    metadata = {},
  ) => {
    const socket = socketRef.current
    if (socket) {
      const now = Date.now()
      // Keep machine-readable area context out of the operator-facing transcript.
      setChatHistory(prev => [...prev, { role: 'user', content: displayMessage, mode: interactionMode, robot_id: robotId, ts: now }])
      setLogs(prev => {
        const next = [...prev, { ts: now, level: 'user', msg: displayMessage }]
        return next.length > 2000 ? next.slice(-2000) : next
      })
      if (!socket.connected) {
        socket.connect()
        setLogs(prev => {
          const next = [...prev, { ts: Date.now(), level: 'warn', msg: '链路恢复中，消息已进入发送队列。' }]
          return next.length > 2000 ? next.slice(-2000) : next
        })
      }
      socket.emit('ai_chat', {
        ...metadata,
        message,
        display_message: displayMessage,
        mode: interactionMode,
        robot_id: robotId,
      })
    }
  }, [])
  // Get raw socket reference for cockpit.
  const getSocket = useCallback(() => socketRef.current, [])

  return {
    connected,
    systemStatus,
    worldState,
    skillCatalog,
    logs,
    lastSkillResult,
    lastAiPlan,
    lastAiReport,
    aiThinking,
    aiThoughts,
    aiStream,
    sensorCamera,
    sensorCameras,
    sensorScene,
    sensorLidar,
    cockpitOpen,
    cockpitInitialView,
    chatHistory,
    agentMessages,
    commLinks,
    executeSkill,
    commanderProgress,
    selectRobot,
    setMode,
    submitAiTask,
    stopExecution,
    initSystem,
    openCockpit,
    closeCockpit,
    getSocket,
    sendChat,
    registerRobot,
  }
}
