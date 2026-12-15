import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/broker/paytm_oauth_service.dart';
import 'package:mobile/core/config/qa_config.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/core/network/websocket_manager.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Stage-11F-A QA Config URL validation', () {
    test('Rejects external, HTTPS, empty, and non-loopback URLs', () {
      expect(QaConfig.isApprovedLoopbackUrl(''), isFalse);
      expect(
        QaConfig.isApprovedLoopbackUrl('https://rahuulradar.duckdns.org'),
        isFalse,
      );
      expect(QaConfig.isApprovedLoopbackUrl('http://192.168.1.10:8000'), isFalse);
      expect(QaConfig.isApprovedLoopbackUrl('https://127.0.0.1:8000'), isFalse);
      expect(
        () => QaConfig.resolveQaBaseUrl('https://rahuulradar.duckdns.org'),
        throwsStateError,
      );
    });

    test('Accepts and normalizes loopback http://127.0.0.1 and localhost', () {
      expect(QaConfig.isApprovedLoopbackUrl('http://127.0.0.1:8000'), isTrue);
      expect(
        QaConfig.resolveQaBaseUrl('http://127.0.0.1:8000'),
        'http://127.0.0.1:8000/api/v1',
      );
      expect(
        QaConfig.resolveQaBaseUrl('http://127.0.0.1:8000/api/v1/'),
        'http://127.0.0.1:8000/api/v1',
      );
      expect(
        QaConfig.resolveQaOrigin('http://127.0.0.1:8000/api/v1'),
        'http://127.0.0.1:8000',
      );
      expect(QaConfig.isApprovedLoopbackUrl('http://localhost:8000'), isTrue);
    });
  });

  if (!QaConfig.isQaMode) {
    test('Default non-QA build preserves Production mode behavior', () {
      expect(QaConfig.isQaMode, isFalse);
      expect(NetworkManager.instance.isProduction(), isTrue);
    });
  } else {
    group('Stage-11F-A RR_QA_MODE runtime isolation', () {
      test('Ignores Production SharedPreferences and forces loopback + dummy key', () async {
        SharedPreferences.setMockInitialValues({
          NetworkManager.keyUserSavedUrl: 'https://rahuulradar.duckdns.org',
          NetworkManager.keyLastWorkingServer: 'https://rahuulradar.duckdns.org',
          NetworkManager.keyEnv: 'Production',
        });

        await NetworkManager.instance.init();

        expect(NetworkManager.instance.isProduction(), isFalse);
        expect(NetworkManager.instance.baseUrl, 'http://127.0.0.1:8000/api/v1');

        final localHeaders = NetworkManager.instance.defaultHeaders(
          targetUrl: 'http://127.0.0.1:8000/api/v1/portfolio',
        );
        expect(
          localHeaders['X-Api-Key'],
          'RAHUUL_RADAR_LOCAL_QA_ONLY_NOT_A_SECRET',
        );

        final extHeaders = NetworkManager.instance.defaultHeaders(
          targetUrl: 'https://rahuulradar.duckdns.org/api/v1/portfolio',
        );
        expect(extHeaders.containsKey('X-Api-Key'), isFalse);

        await NetworkManager.instance.saveUserSettings(
          'https://evil.example.com',
          '8000',
          'Production',
        );
        final prefs = await SharedPreferences.getInstance();
        expect(
          prefs.getString(NetworkManager.keyUserSavedUrl),
          'https://rahuulradar.duckdns.org',
        );
        expect(prefs.getString(NetworkManager.keyEnv), 'Production');
      });

      test('TradingAuthManager uses dummy key only and blocks storage writes', () async {
        final auth = TradingAuthManager();
        expect(await auth.getTradingKey(), 'RAHUUL_RADAR_LOCAL_QA_ONLY_NOT_A_SECRET');
        expect(await auth.hasTradingKey(), isTrue);
        await expectLater(auth.setTradingKey('real_key'), throwsUnsupportedError);
        await expectLater(auth.clearTradingKey(), throwsUnsupportedError);
      });

      test('Paytm OAuth, WebSocket, and Live Order execution are disabled', () async {
        final oauthStarted = await PaytmOAuthService.instance.startOAuth();
        expect(oauthStarted, isFalse);

        WebSocketManager.instance.connect(url: 'wss://rahuulradar.duckdns.org/api/v1/ws');
        expect(
          WebSocketManager.instance.connectionState,
          WebSocketConnectionState.disconnected,
        );

        final repo = OrderRepository();
        await expectLater(
          repo.executeOrder(
            symbol: 'INFY',
            action: 'BUY',
            quantity: 1,
            orderType: 'MARKET',
            stopLoss: 1400,
          ),
          throwsUnsupportedError,
        );
        await expectLater(repo.cancelOrder('ORD-1'), throwsUnsupportedError);
      });
    });
  }
}
