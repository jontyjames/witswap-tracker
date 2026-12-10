"""Phone alerts through ntfy.sh. Install the ntfy app and subscribe to your NTFY_TOPIC."""
import logging
import os

import requests

import config

logger = logging.getLogger(__name__)
SITE_URL = os.environ.get('SITE_URL', 'https://marinebuoytracker.onrender.com/')


def send(title, message, priority='default', tags='ocean'):
    if not config.NTFY_TOPIC:
        logger.info('Alert (ntfy off): %s | %s', title, message)
        return False
    try:
        r = requests.post(f'{config.NTFY_SERVER}/{config.NTFY_TOPIC}',
                          data=message.encode('utf-8'),
                          headers={'Title': title.encode('utf-8'), 'Priority': priority,
                                   'Tags': tags, 'Click': SITE_URL},
                          timeout=10)
        r.raise_for_status()
        logger.info('Alert sent: %s', title)
        return True
    except requests.RequestException as e:
        logger.warning('Alert failed: %s', e)
        return False
