import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class RejectExternalHttpOverrides extends HttpOverrides {
  @override
  HttpClient createHttpClient(SecurityContext? context) {
    throw StateError(
      'External dart:io HttpClient network access is forbidden in isolated tests.',
    );
  }
}

MockClient buildDeterministicRepoMockClient({
  List<String>? recordedRequests,
  bool rejectPortfolioWith401 = false,
}) {
  return MockClient((req) async {
    if (req.url.host.toLowerCase().contains('duckdns.org')) {
      fail('Test attempted to contact production host: ${req.url}');
    }
    recordedRequests?.add('${req.method} ${req.url.path}');

    final path = req.url.path;
    if (path.endsWith('/health')) {
      return http.Response(
        jsonEncode({
          'status': 'online',
          'version': '1.0.0',
          'python_version': '3.11.13',
          'market_status': 'CLOSED',
          'provider': 'Paytm Money',
          'provider_health': 'HEALTHY',
          'paytm_authenticated': true,
        }),
        200,
      );
    }

    if (path.endsWith('/scanner/swing')) {
      return http.Response(
        jsonEncode({
          'total_scanned': 200,
          'total_universe': 200,
          'qualified_count': 1,
          'qualified_results': [
            {
              'symbol': 'TCS.NS',
              'company': 'Tata Consultancy Services',
              'sector': 'IT',
              'price': 4120.0,
              'signal': 'BUY',
              'score': 86.0,
              'confidence': 88.0,
              'trend': 'BULLISH',
              'volume': '2.1M',
              'risk_reward': '1:2.2',
              'entry': 4120.0,
              'sl': 3980.0,
              'target_1': 4350.0,
              'trade_grade': 'A',
              'risk_grade': 'LOW',
              'timestamp': '2026-12-12 15:15:00',
            },
          ],
          'last_updated': '2026-12-12 15:15:00',
          'status': 'COMPLETED',
          'market_quality': 'HIGH',
          'provider': 'Paytm Money',
          'provider_health': 'HEALTHY',
          'market_status': 'CLOSED',
        }),
        200,
      );
    }

    if (path.endsWith('/portfolio')) {
      final apiKey = req.headers['X-Api-Key'] ?? '';
      if (rejectPortfolioWith401 || apiKey.isEmpty) {
        return http.Response(
          jsonEncode({
            'detail':
                'Unauthorized: Trading API key required in X-Api-Key or Authorization header.',
          }),
          401,
        );
      }
      return http.Response(
        jsonEncode({
          'summary': {
            'starting_capital': 1000000.0,
            'total_capital': 1012500.0,
            'available_cash': 912500.0,
            'used_margin': 100000.0,
            'unrealized_pnl': 2500.0,
            'realized_pnl': 10000.0,
            'today_pnl': 2500.0,
            'total_equity': 1015000.0,
            'overall_return_pct': 1.5,
          },
          'open_positions': [
            {
              'id': 'PAPER-1',
              'symbol': 'TCS.NS',
              'direction': 'BUY',
              'exchange': 'NSE',
              'qty': 10,
              'entry_price': 4100.0,
              'cmp': 4125.0,
              'sl': 3980.0,
              'target': 4350.0,
              'unrealized_pnl': 250.0,
              'used_margin': 41000.0,
              'entry_time': '2026-12-12 10:00:00',
              'risk_reward': '1:2.0',
              'status': 'OPEN',
            },
          ],
          'closed_positions': [],
        }),
        200,
      );
    }

    if (path.endsWith('/journal')) {
      return http.Response(
        jsonEncode({
          'trades': [
            {
              'id': 'TRD-1',
              'symbol': 'INFY.NS',
              'direction': 'BUY',
              'entry_price': 1500.0,
              'exit_price': 1560.0,
              'qty': 10,
              'pnl': 600.0,
              'return_pct': 4.0,
              'result': 'WIN',
              'strategy': 'SWING',
              'entry_time': '2026-12-10 10:00:00',
              'exit_time': '2026-12-11 14:30:00',
            },
          ],
          'analytics': {
            'total_trades': 1,
            'wins': 1,
            'losses': 0,
            'win_rate': 100.0,
            'total_pnl': 600.0,
            'profit_factor': 2.0,
          },
        }),
        200,
      );
    }

    return http.Response('Not mocked: $path', 404);
  });
}
