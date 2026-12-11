import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Manages secure local provisioning, retrieval, and deletion of the master administrative
/// token (RADAR_ADMIN_TOKEN) using OS hardware-backed keystores (Android Keystore and iOS Keychain).
///
/// Security Constraints:
/// - Never hardcodes, embeds, or distributes administrative credentials in source code.
/// - Never prints, logs, or exposes credential values in logs, exceptions, or console output.
/// - Strictly isolated to administrative credentials ('radar_admin_auth_token');
///   routine trading credentials ('radar_trading_api_key') are never stored or managed here.
/// - Operates strictly as a local secure storage custodian; does NOT validate
///   tokens against the backend or claim a stored token is authentic.
/// - Never persists credentials to SharedPreferences, plain files, or external caches.
class AdminAuthManager {
  static final AdminAuthManager _instance = AdminAuthManager._internal();
  static AdminAuthManager get instance => _instance;

  static const String _storageKey = 'radar_admin_auth_token';

  final FlutterSecureStorage _storage;

  /// Default production constructor with hardware-backed platform configurations
  AdminAuthManager._internal()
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
  AdminAuthManager({FlutterSecureStorage? storage})
      : _storage = storage ??
            const FlutterSecureStorage(
              aOptions: AndroidOptions(
                encryptedSharedPreferences: true,
              ),
              iOptions: IOSOptions(
                accessibility: KeychainAccessibility.first_unlock,
              ),
            );

  /// Retrieves the provisioned admin token from secure OS storage.
  ///
  /// Returns `null` if no token has been provisioned, if the token is empty,
  /// or if a platform storage read error occurs. Never throws or leaks secrets.
  Future<String?> getAdminToken() async {
    try {
      final token = await _storage.read(key: _storageKey);
      if (token == null) {
        return null;
      }
      final trimmed = token.trim();
      return trimmed.isNotEmpty ? trimmed : null;
    } catch (e) {
      debugPrint('AdminAuthManager: Failed to read admin token from secure storage.');
      return null;
    }
  }

  /// Securely persists a provisioned admin token.
  ///
  /// Rejects empty or whitespace-only tokens with an [ArgumentError].
  /// Trims leading and trailing whitespace prior to persistence.
  /// Does NOT validate the token against the backend server.
  Future<void> setAdminToken(String token) async {
    final trimmed = token.trim();
    if (trimmed.isEmpty) {
      throw ArgumentError('Admin token cannot be empty or whitespace-only.');
    }

    try {
      await _storage.write(key: _storageKey, value: trimmed);
    } catch (e) {
      debugPrint('AdminAuthManager: Failed to write admin token to secure storage.');
      rethrow;
    }
  }

  /// Deletes the provisioned admin token from secure OS storage.
  Future<void> clearAdminToken() async {
    try {
      await _storage.delete(key: _storageKey);
    } catch (e) {
      debugPrint('AdminAuthManager: Failed to clear admin token from secure storage.');
      rethrow;
    }
  }

  /// Checks whether a valid non-empty admin token is currently provisioned in secure storage.
  ///
  /// Returns `true` if a non-empty token is present; `false` otherwise.
  /// Note: A `true` return indicates local presence only, NOT server-side validation.
  Future<bool> hasAdminToken() async {
    try {
      final token = await getAdminToken();
      return token != null && token.isNotEmpty;
    } catch (_) {
      return false;
    }
  }
}
