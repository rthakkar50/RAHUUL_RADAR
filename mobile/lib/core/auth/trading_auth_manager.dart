import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import '../config/qa_config.dart';

/// Manages secure local provisioning and retrieval of the trading API key
/// using OS-backed keystores (Android Keystore and iOS Keychain).
///
/// Security Constraints:
/// - Never hardcodes or distributes any API keys or credentials.
/// - Never persists credentials to SharedPreferences, external files, or logs.
/// - Operates strictly as a local secure storage facility; does NOT validate
///   keys against the backend or claim a stored key is authentic.
/// - Strictly isolated to trading credentials ('radar_trading_api_key');
///   administrator credentials (RADAR_ADMIN_TOKEN) are never stored or managed here.
class TradingAuthManager {
  static final TradingAuthManager _instance = TradingAuthManager._internal();
  static TradingAuthManager get instance => _instance;

  static const String _storageKey = 'radar_trading_api_key';

  final FlutterSecureStorage _storage;

  /// Default production constructor with hardware-backed platform configurations
  TradingAuthManager._internal()
      : _storage = const FlutterSecureStorage(
          aOptions: AndroidOptions(
            encryptedSharedPreferences: true,
          ),
          iOptions: IOSOptions(
            accessibility: KeychainAccessibility.first_unlock,
          ),
        );

  /// Test-friendly constructor allowing dependency injection of a custom storage backend
  @visibleForTesting
  TradingAuthManager({FlutterSecureStorage? storage})
      : _storage = storage ??
            const FlutterSecureStorage(
              aOptions: AndroidOptions(
                encryptedSharedPreferences: true,
              ),
              iOptions: IOSOptions(
                accessibility: KeychainAccessibility.first_unlock,
              ),
            );

  /// Retrieves the provisioned trading API key from secure OS storage.
  ///
  /// Returns `null` if no key has been provisioned, if the key is empty,
  /// or if a platform storage read error occurs. Never throws or leaks secrets.
  Future<String?> getTradingKey() async {
    if (QaConfig.isQaMode) {
      return QaConfig.validatedApiKey;
    }
    try {
      final key = await _storage.read(key: _storageKey);
      if (key == null) {
        return null;
      }
      final trimmed = key.trim();
      return trimmed.isNotEmpty ? trimmed : null;
    } catch (e) {
      debugPrint('TradingAuthManager: Failed to read trading key from secure storage.');
      return null;
    }
  }

  /// Securely persists a provisioned trading API key.
  ///
  /// Rejects empty or whitespace-only keys with an [ArgumentError].
  /// Trims leading and trailing whitespace prior to persistence.
  /// Does NOT validate the key against the backend server.
  Future<void> setTradingKey(String key) async {
    if (QaConfig.isQaMode) {
      throw UnsupportedError('Trading key writes are disabled in QA mode.');
    }
    final trimmed = key.trim();
    if (trimmed.isEmpty) {
      throw ArgumentError('Trading API key cannot be empty or whitespace-only.');
    }

    try {
      await _storage.write(key: _storageKey, value: trimmed);
    } catch (e) {
      debugPrint('TradingAuthManager: Failed to write trading key to secure storage.');
      rethrow;
    }
  }

  /// Deletes the provisioned trading API key from secure OS storage.
  Future<void> clearTradingKey() async {
    if (QaConfig.isQaMode) {
      throw UnsupportedError('Trading key clear is disabled in QA mode.');
    }
    try {
      await _storage.delete(key: _storageKey);
    } catch (e) {
      debugPrint('TradingAuthManager: Failed to clear trading key from secure storage.');
      rethrow;
    }
  }

  /// Checks whether a valid non-empty trading API key is currently provisioned in secure storage.
  ///
  /// Returns `true` if a non-empty key is present; `false` otherwise.
  /// Note: A `true` return indicates local presence only, NOT server-side validation.
  Future<bool> hasTradingKey() async {
    try {
      final key = await getTradingKey();
      return key != null && key.isNotEmpty;
    } catch (_) {
      return false;
    }
  }
}
