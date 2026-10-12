from bot_utilities.config_loader import load_current_language, load_instructions, config

# Chatbot and discord config

instructions = load_instructions()
allow_dm = config.get('ALLOW_DM', True)
active_channels = set()
trigger_words = config.get('TRIGGER', [])
smart_mention = config.get('SMART_MENTION', True)
presences = config.get('PRESENCES', ["How can I assist you?"])
presences_disabled = config.get('DISABLE_PRESENCE', False)
internet_access = config.get('INTERNET_ACCESS', False)
instruc_config = config.get('DEFAULT_INSTRUCTION', 'assist')

# Message history and config
message_history = {}
MAX_HISTORY = config.get('MAX_HISTORY', 8)
replied_messages = {}
active_channels = {}

# Accessability
current_language = load_current_language()
