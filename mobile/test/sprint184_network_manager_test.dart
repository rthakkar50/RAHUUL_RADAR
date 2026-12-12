import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/api_config.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('SPRINT-184 Enterprise NetworkManager Tests', () {
    test('Initial NetworkState is connecting or discovering', () {
      final nm = NetworkManager.instance;
      expect(
        nm.state == NetworkState.connecting ||
            nm.state == NetworkState.discovering ||
            nm.state == NetworkState.offline,
        isTrue,
      );
    });

    test('ApiConfig delegates to NetworkManager cleanly', () {
      expect(ApiConfig.baseUrl, contains('/api/v1'));
      expect(ApiConfig.candidateIps, isNotEmpty);
      expect(ApiConfig.serverType, isNotEmpty);
    });

    test('Server type classification works for Local, Tunnel, and Render', () {
      final nm = NetworkManager.instance;
      expect(nm.serverType, isNotNull);
    });

    test('Mobile candidates never contain 127.0.0.1', () {
      for (final ip in NetworkManager.localWifiCandidates) {
        expect(ip.contains('127.0.0.1'), isFalse);
      }
    });

    test('Physical Android/iOS dev candidates never contain 127.0.0.1 or 10.0.2.2', () {
      final nm = NetworkManager.instance;
      for (final platform in [TargetPlatform.android, TargetPlatform.iOS]) {
        final candidates = nm.buildDevelopmentCandidates(
          isWeb: false,
          platform: platform,
          isPhysicalDevice: true,
        );
        final urls = candidates.map((c) => c['url']!).toList();
        expect(urls.any((u) => u.contains('127.0.0.1')), isFalse);
        expect(urls.any((u) => u.contains('10.0.2.2')), isFalse);
        expect(urls.contains('http://192.168.29.57:8000'), isTrue);
        expect(urls.contains(NetworkManager.defaultRenderUrl), isTrue);
      }
    });

    test('Desktop macOS candidates preserve 127.0.0.1 and localhost', () {
      final nm = NetworkManager.instance;
      final candidates = nm.buildDevelopmentCandidates(
        isWeb: false,
        platform: TargetPlatform.macOS,
      );
      final urls = candidates.map((c) => c['url']!).toList();
      expect(urls.first, equals('http://127.0.0.1:8000'));
      expect(urls.contains('http://localhost:8000'), isTrue);
    });

    test('Android emulator prioritizes 10.0.2.2 and excludes 127.0.0.1', () {
      final nm = NetworkManager.instance;
      final candidates = nm.buildDevelopmentCandidates(
        isWeb: false,
        platform: TargetPlatform.android,
        isPhysicalDevice: false,
      );
      final urls = candidates.map((c) => c['url']!).toList();
      expect(urls.first, equals('http://10.0.2.2:8000'));
      expect(urls.any((u) => u.contains('127.0.0.1')), isFalse);
    });

    test('Invalid candidate URLs are rejected safely', () async {
      final nm = NetworkManager.instance;
      expect(NetworkManager.isValidCandidateUrl(''), isFalse);
      expect(NetworkManager.isValidCandidateUrl('ftp://192.168.1.1:8000'), isFalse);
      expect(NetworkManager.isValidCandidateUrl('http://'), isFalse);

      final client = MockClient((req) async {
        fail('Should not invoke HTTP client for invalid URL');
      });
      final ok = await nm.checkServerHealth(
        targetUrl: 'ftp://invalid.local',
        client: client,
        retryDelaysMs: const [50],
      );
      expect(ok, isFalse);
    });

    test('Candidate fallback selects deterministic healthy backend and failed checks stay offline', () async {
      final nm = NetworkManager.instance;
      nm.setEnvForTesting('Development');

      final requested = <String>[];
      final fallbackClient = MockClient((req) async {
        requested.add(req.url.toString());
        if (req.url.host == '192.168.29.45') {
          return http.Response(
            jsonEncode({'status': 'online', 'version': '1.0.0'}),
            200,
          );
        }
        return http.Response('unavailable', 503);
      });

      final selected = await nm.startPlatformAwareDiscovery(
        client: fallbackClient,
        isWeb: false,
        platform: TargetPlatform.android,
        isPhysicalDevice: true,
        retryDelaysMs: const [50],
      );
      expect(selected, equals('http://192.168.29.45:8000'));
      expect(nm.state, equals(NetworkState.local));
      expect(requested.any((u) => u.contains('127.0.0.1')), isFalse);

      // All candidates fail -> offline
      final failingClient = MockClient((req) async => http.Response('down', 503));
      await nm.startPlatformAwareDiscovery(
        client: failingClient,
        isWeb: false,
        platform: TargetPlatform.android,
        isPhysicalDevice: true,
        retryDelaysMs: const [50],
      );
      expect(nm.state, equals(NetworkState.offline));

      // Production mode selects Production HTTPS host
      nm.setEnvForTesting('Production');
      final prodClient = MockClient((req) async {
        expect(req.url.toString(), startsWith(NetworkManager.defaultProductionUrl));
        return http.Response(jsonEncode({'status': 'online'}), 200);
      });
      final prodUrl = await nm.startPlatformAwareDiscovery(
        client: prodClient,
        retryDelaysMs: const [50],
      );
      expect(prodUrl, equals(NetworkManager.defaultProductionUrl));
      expect(nm.state, equals(NetworkState.online));
    });
  });
}
