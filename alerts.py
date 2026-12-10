"""Phone alerts through ntfy.sh. Install the ntfy app and subscribe to your NTFY_TOPIC."""
import logging
import os

import requests

import config

logger = logging.getLogger(__name__)
SITE_URL = os.environ.get('SITE_URL', 'https://marinebuoytracker.onrender.com/')


PRIORITY = {'min': 1, 'low': 2, 'default': 3, 'high': 4, 'urgent': 5}


def send(title, message, priority='default', tags='ocean'):
    """Push a notification. Published as JSON so titles like "Waimārama" arrive intact."""
    if not config.NTFY_TOPIC:
        logger.info('Alert (ntfy off): %s | %s', title, message)
        return False
    try:
        r = requests.post(f'{config.NTFY_SERVER}/', timeout=10, json={
            'topic': config.NTFY_TOPIC, 'title': title, 'message': message,
            'priority': PRIORITY.get(priority, 3), 'tags': tags.split(','), 'click': SITE_URL})
        r.raise_for_status()
        logger.info('Alert sent: %s', title)
        return True
    except requests.RequestException as e:
        logger.warning('Alert failed: %s', e)
        return False
