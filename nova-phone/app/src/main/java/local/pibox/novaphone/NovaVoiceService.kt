package local.pibox.novaphone

import android.service.voice.VoiceInteractionService

/**
 * Con esto Android considera a Nova un asistente de verdad y la ofrece en la
 * lista de asistentes del sistema. Sin un VoiceInteractionService declarado,
 * el rol ROLE_ASSISTANT se niega aunque haya una actividad con ACTION_ASSIST.
 */
class NovaVoiceService : VoiceInteractionService()
