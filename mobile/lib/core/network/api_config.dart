import 'dart:async';
import 'network_manager.dart';

enum ServerConnectionState {
  connecting,
  checking,
  wakingServer,
  online,
  offline,
  local,
  cloud,
}

class ApiConfig {
  static const int timeoutSeconds = 60;
  static const int healthTimeoutSeconds = 8;

  static List<String> get candidateIps => NetworkManager.localWifiCandidates;

  static ServerConnectionState get connectionState {
    switch (NetworkManager.instance.state) {
      case NetworkState.connecting:
        return ServerConnectionState.connecting;
      case NetworkState.discovering:
      case NetworkState.checking:
        return ServerConnectionState.checking;
      case NetworkState.local:
        return ServerConnectionState.local;
      case NetworkState.render:
      case NetworkState.tunnel:
      case NetworkState.online:
        return ServerConnectionState.online;
      case NetworkState.offline:
      case NetworkState.error:
        return ServerConnectionState.offline;
    }
  }

  static int get lastLatencyMs => NetworkManager.instance.latencyMs;
  static DateTime? get lastPingTime => NetworkManager.instance.lastPingTime;
  static String get serverVersion => NetworkManager.instance.serverVersion;
  static String get pythonVersion => NetworkManager.instance.pythonVersion;
  static String get marketStatus => NetworkManager.instance.marketStatus;
  static String get statusMessage => 'Connected to ${NetworkManager.instance.serverType} server (${NetworkManager.instance.latencyMs} ms)';

  static String get serverType => NetworkManager.instance.serverType;
  static String get localIp => NetworkManager.instance.userSavedUrl;
  static String get activeIp => NetworkManager.instance.activeUrl;
  static String get port => '8000';
  static String get env => 'Production';

  static String get baseUrl => NetworkManager.instance.baseUrl;

  /// Dynamically derives the secure WebSocket URL (WSS/WS) from the active REST baseUrl.
  /// Converts HTTPS -> WSS and HTTP -> WS while preserving host and port.
  /// Maps to the STEP 224-B endpoint (/api/v1/ws or /ws/v1).
  /// Rejects remote plaintext ws:// connections in production/release mode.
  /// Never appends credentials, tokens, or query parameters.
  static String get wsUrl {
    final rawBase = baseUrl.trim();
    if (rawBase.isEmpty) {
      return '';
    }
    final uri = Uri.tryParse(rawBase);
    if (uri == null || !uri.hasScheme || uri.host.trim().isEmpty) {
      return '';
    }

    final String targetScheme;
    if (uri.scheme == 'https') {
      targetScheme = 'wss';
    } else if (uri.scheme == 'http') {
      final host = uri.host.toLowerCase();
      final isLocal = host == 'localhost' ||
          host == '127.0.0.1' ||
          host == '10.0.2.2' ||
          host.startsWith('192.168.') ||
          host == '::1';

      if (NetworkManager.instance.isProduction() && !isLocal) {
        logProductionEvent('WARNING', 'Insecure plaintext WebSocket rejected on remote host in production: ${uri.host}');
        return '';
      }
      targetScheme = 'ws';
    } else if (uri.scheme == 'wss') {
      targetScheme = 'wss';
    } else if (uri.scheme == 'ws') {
      final host = uri.host.toLowerCase();
      final isLocal = host == 'localhost' ||
          host == '127.0.0.1' ||
          host == '10.0.2.2' ||
          host.startsWith('192.168.') ||
          host == '::1';

      if (NetworkManager.instance.isProduction() && !isLocal) {
        logProductionEvent('WARNING', 'Insecure plaintext ws:// rejected on remote host in production: ${uri.host}');
        return '';
      }
      targetScheme = 'ws';
    } else {
      return '';
    }

    final rawPath = uri.path.replaceAll(RegExp(r'/+$'), '');
    final String targetPath;
    if (rawPath.endsWith('/api/v1')) {
      targetPath = '$rawPath/ws';
    } else if (rawPath.isEmpty || rawPath == '/') {
      targetPath = '/ws/v1';
    } else {
      targetPath = '$rawPath/ws';
    }

    final wsUri = uri.replace(
      scheme: targetScheme,
      path: targetPath,
      query: null,
      fragment: null,
      userInfo: '',
    );
    return wsUri.toString();
  }

  static Map<String, String> defaultHeaders({Map<String, String>? extraHeaders}) {
    return NetworkManager.instance.defaultHeaders(extraHeaders: extraHeaders);
  }

  static Map<String, String> adminHeaders({Map<String, String>? extraHeaders, String? targetUrl}) {
    return NetworkManager.instance.adminHeaders(extraHeaders: extraHeaders, targetUrl: targetUrl);
  }

  static bool isTrustedAdminTarget(String url) {
    return NetworkManager.instance.isTrustedAdminTarget(url);
  }

  static Map<String, String> sanitizeHeadersForRedirectWithAdmin({
    required Map<String, String> headers,
    required Uri originalUri,
    required Uri redirectUri,
  }) {
    return NetworkManager.instance.sanitizeHeadersForRedirectWithAdmin(
      headers: headers,
      originalUri: originalUri,
      redirectUri: redirectUri,
    );
  }

  static Future<void> init() async {
    await NetworkManager.instance.init();
  }

  static Future<bool> performStagedHealthCheck({String? targetIp}) async {
    return await NetworkManager.instance.checkServerHealth(targetUrl: targetIp);
  }

  static Future<String> autoDiscoverReachableServer() async {
    return await NetworkManager.instance.startPlatformAwareDiscovery();
  }

  static Future<Map<String, dynamic>> testConnectionDetails() async {
    final diagData = await NetworkManager.instance.runFullDiagnostics();
    return {
      'resolvedUrl': diagData['currentUrl'],
      'latencyMs': diagData['latencyMs'],
      'httpStatus': diagData['httpStatus'],
      'apiVersion': diagData['serverVersion'] ?? '1.0.0',
      'serverName': diagData['serverType'],
      'pythonVersion': diagData['pythonVersion'],
      'scannerStatus': 'OPERATIONAL',
      'diagnostics': diagData['diagnostics'],
    };
  }

  static bool validateConfig() => true;

  static void logProductionEvent(String level, String message) {
    NetworkManager.instance.logEvent(level, message);
  }

  static Future<void> saveSettings(String ip, String p, String environment) async {
    await NetworkManager.instance.saveUserSettings(ip, p, environment);
  }
}
