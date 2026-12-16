"""
Broker Factory and Credential Manager
Handles secure storage and retrieval of broker credentials
"""
from app.brokers.base import BrokerInterface
from app.brokers.angelone import AngelOneBroker
from cryptography.fernet import Fernet
from flask import current_app
import logging
import base64

logger = logging.getLogger(__name__)


def _supported_brokers():
    from app.models.broker_account import BrokerName
    # Brokers with a BrokerInterface implementation. Add to this when adding a branch below.
    return frozenset({BrokerName.ANGELONE})


SUPPORTED_BROKERS = _supported_brokers()


def get_fernet():
    key = current_app.config.get('ENCRYPTION_KEY')
    if not key:
        raise ValueError("ENCRYPTION_KEY not configured")
    if isinstance(key, str):
        key = key.encode()
    return Fernet(key)


def encrypt_credential(plaintext: str) -> str:
    """Encrypt a credential string for storage."""
    f = get_fernet()
    return f.encrypt(plaintext.encode()).decode()


def decrypt_credential(ciphertext: str) -> str:
    """Decrypt a stored credential."""
    f = get_fernet()
    return f.decrypt(ciphertext.encode()).decode()


def get_broker(broker_account) -> BrokerInterface:
    """
    Factory method. Returns a configured, authenticated broker instance.
    Adding a new broker: add a new elif branch with your BrokerInterface implementation.
    """
    from app.models.broker_account import BrokerName

    try:
        api_key = decrypt_credential(broker_account.encrypted_api_key) if broker_account.encrypted_api_key else ''
        password = decrypt_credential(broker_account.encrypted_password) if broker_account.encrypted_password else ''
        totp = decrypt_credential(broker_account.encrypted_totp_secret) if broker_account.encrypted_totp_secret else ''

        if broker_account.broker_name == BrokerName.ANGELONE:
            broker = AngelOneBroker(
                api_key=api_key,
                client_id=broker_account.client_id,
                password=password,
                totp_secret=totp
            )

        # Future brokers:
        # elif broker_account.broker_name == BrokerName.ZERODHA:
        #     from app.brokers.zerodha import ZerodhaBroker
        #     broker = ZerodhaBroker(api_key=api_key, ...)

        # elif broker_account.broker_name == BrokerName.UPSTOX:
        #     from app.brokers.upstox import UpstoxBroker
        #     broker = UpstoxBroker(api_key=api_key, ...)

        else:
            raise ValueError(f"Unsupported broker: {broker_account.broker_name}")

        if not broker.authenticate():
            raise Exception(f"Authentication failed for {broker_account.broker_name.value}")

        return broker

    except Exception as e:
        logger.exception(f"Failed to initialize broker {broker_account.broker_name}: {e}")
        raise
