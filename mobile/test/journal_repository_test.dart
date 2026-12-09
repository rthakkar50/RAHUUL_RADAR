import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/repositories/journal_repository.dart';

void main() {
  late DebugPrintCallback originalDebugPrint;
  late List<String> capturedLogs;

  setUp(() {
    originalDebugPrint = debugPrint;
    capturedLogs = [];
    debugPrint = (String? message, {int? wrapWidth}) {
      if (message != null) {
        capturedLogs.add(message);
      }
    };
  });

  tearDown(() {
    debugPrint = originalDebugPrint;
  });

  test('1. Successful journal parsing without logging headers, body, or tokens', () async {
    const secretHeaderVal = 'Bearer synth_super_secret_jwt_999';
    const secretBodyMarker = 'SENSITIVE_TRADE_PAYLOAD_MARKER_XYZ';

    final mockClient = MockClient((request) async {
      return http.Response(
        jsonEncode({
          'trades': [
            {
              'id': 'T1',
              'symbol': 'RELIANCE',
              'signal': 'BUY',
              'entry_price': 1320.0,
              'exit_price': 1340.0,
              'sl': 1300.0,
              'target': 1360.0,
              'qty': 10,
              'pnl': 200.0,
              'pnl_pct': 1.5,
              'r_multiple': '+1.0R',
              'trade_date': '2026-12-09',
              'duration': '1h',
              'result': 'WIN',
              'exit_reason': secretBodyMarker,
              'ai_score': 90.0,
              'confidence': 92.0,
              'trend': 'UP',
              'momentum': 'STRONG',
              'volume': 'HIGH',
              'structure': 'BREAKOUT',
            },
          ],
          'analytics': {
            'total_trades': 1,
            'winning_trades': 1,
            'losing_trades': 0,
            'win_rate': 100.0,
            'average_profit': 200.0,
            'average_loss': 0.0,
            'profit_factor': 2.0,
            'average_hold_time': '1h',
            'daily_pnl': [],
            'monthly_pnl': [],
          },
          'timestamp': 1700000000.0,
        }),
        200,
        headers: {
          'authorization': secretHeaderVal,
          'set-cookie': 'session=secret_cookie_abc',
        },
      );
    });

    final repo = JournalRepository(client: mockClient);
    final res = await repo.getJournal(limit: 25);

    expect(res.trades.length, 1);
    expect(res.trades.first.symbol, 'RELIANCE');
    expect(res.trades.first.pnl, 200.0);
    expect(res.analytics.totalTrades, 1);

    final allLogs = capturedLogs.join('\n');
    expect(allLogs.contains(secretHeaderVal), isFalse);
    expect(allLogs.contains('secret_cookie_abc'), isFalse);
    expect(allLogs.contains(secretBodyMarker), isFalse);
    expect(allLogs.contains('Response Headers'), isFalse);
    expect(allLogs.contains('Response Body'), isFalse);
    expect(allLogs.contains('GET /journal status=200'), isTrue);
  });

  test('2. HTTP error response throws structured error without leaking body/headers', () async {
    const secretErrDetail = 'INTERNAL_ACCOUNT_SECRET_ERR_DETAIL';
    final mockClient = MockClient((request) async {
      return http.Response(
        jsonEncode({'detail': secretErrDetail}),
        401,
        headers: {'x-secret-auth': 'token_value_12345'},
      );
    });

    final repo = JournalRepository(client: mockClient);
    await expectLater(
      repo.getJournal(),
      throwsA(isA<Exception>()),
    );

    final allLogs = capturedLogs.join('\n');
    expect(allLogs.contains(secretErrDetail), isFalse);
    expect(allLogs.contains('token_value_12345'), isFalse);
    expect(allLogs.contains('GET /journal status=401'), isTrue);
  });

  test('3. TimeoutException throws structured timeout error without leaking internals', () async {
    final mockClient = MockClient((request) async {
      throw TimeoutException('secret_upstream_host_details');
    });

    final repo = JournalRepository(client: mockClient);
    await expectLater(
      repo.getJournal(),
      throwsA(predicate((e) => e.toString().contains('timed out'))),
    );

    final allLogs = capturedLogs.join('\n');
    expect(allLogs.contains('secret_upstream_host_details'), isFalse);
    expect(allLogs.contains('TimeoutException'), isTrue);
  });
}
