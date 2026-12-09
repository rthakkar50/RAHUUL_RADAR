import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/api_config.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';

class _CloseTrackingClient extends http.BaseClient {
  final http.Client _inner;
  bool closeCalled = false;

  _CloseTrackingClient(this._inner);

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) {
    return _inner.send(request);
  }

  @override
  void close() {
    closeCalled = true;
    _inner.close();
  }
}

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

  test(
    '1. getAccount maps valid JSON, preserves zeros/nulls, and checks URL & headers',
    () async {
      Uri? capturedUri;
      Map<String, String>? capturedHeaders;
      const secretBodyMarker = 'SECRET_PAPER_BODY_MARKER_001';

      final mockClient = MockClient((request) async {
        capturedUri = request.url;
        capturedHeaders = request.headers;
        return http.Response(
          jsonEncode({
            'starting_capital': 1000000.0,
            'virtual_capital': 1005000.0,
            'available_cash': 955000.0,
            'used_margin': 50000.0,
            'buying_power': 3820000.0,
            'realized_pnl': 0.0,
            'unrealized_pnl': 5000.0,
            'daily_pnl': 5000.0,
            'total_equity': 1005000.0,
            'overall_return_pct': 0.5,
            'open_positions_count': 1,
            'closed_positions_count': 0,
            'is_paper_trading': true,
            'broker_order_placed': false,
            'secret_note': secretBodyMarker,
          }),
          200,
          headers: {'authorization': 'Bearer secret_jwt_token_xyz'},
        );
      });

      final repo = PaperTradingRepository(client: mockClient);
      final account = await repo.getAccount();

      expect(
        capturedUri.toString(),
        '${ApiConfig.baseUrl}/paper-trading/account',
      );
      expect(capturedHeaders, isNotNull);
      expect(account.startingCapital, 1000000.0);
      expect(account.realizedPnl, 0.0);
      expect(account.closedPositionsCount, 0);
      expect(account.openPositionsCount, 1);
      expect(account.isPaperTrading, isTrue);
      expect(account.brokerOrderPlaced, isFalse);

      final logs = capturedLogs.join('\n');
      expect(logs.contains(secretBodyMarker), isFalse);
      expect(logs.contains('secret_jwt_token_xyz'), isFalse);
      expect(logs.contains('GET /paper-trading/account status=200'), isTrue);
    },
  );

  test(
    '2. getAccount keeps missing/null fields unavailable without fake capital',
    () async {
      final mockClient = MockClient((request) async {
        return http.Response(jsonEncode({'is_paper_trading': true}), 200);
      });

      final repo = PaperTradingRepository(client: mockClient);
      final account = await repo.getAccount();

      expect(account.startingCapital, isNull);
      expect(account.availableCash, isNull);
      expect(account.totalEquity, isNull);
      expect(account.isPaperTrading, isTrue);
    },
  );

  test('3. getPositions maps open and closed positions accurately', () async {
    Uri? capturedUri;
    final mockClient = MockClient((request) async {
      capturedUri = request.url;
      return http.Response(
        jsonEncode({
          'open_positions': [
            {
              'id': 'pos_1',
              'symbol': 'INFY',
              'direction': 'BUY',
              'qty': 10,
              'entry_price': 1500.0,
              'cmp': 1520.0,
              'unrealized_pnl': 200.0,
              'status': 'OPEN',
              'entry_time': '2026-12-09T10:00:00+05:30',
            },
          ],
          'closed_positions': [
            {
              'id': 'pos_2',
              'symbol': 'RELIANCE',
              'direction': 'BUY',
              'qty': 5,
              'entry_price': 1000.0,
              'exit_price': 1050.0,
              'realized_pnl': 240.0,
              'status': 'CLOSED',
            },
          ],
          'mtm': 200.0,
          'realized_pnl': 240.0,
          'unrealized_pnl': 200.0,
          'is_paper_trading': true,
        }),
        200,
      );
    });

    final repo = PaperTradingRepository(client: mockClient);
    final positions = await repo.getPositions();

    expect(
      capturedUri.toString(),
      '${ApiConfig.baseUrl}/paper-trading/positions',
    );
    expect(positions.openPositions, hasLength(1));
    expect(positions.closedPositions, hasLength(1));
    expect(positions.openPositions.first.symbol, 'INFY');
    expect(positions.closedPositions.first.exitPrice, 1050.0);
    expect(positions.isPaperTrading, isTrue);
  });

  test(
    '4. getJournal maps DB entries and keeps null metadata as null',
    () async {
      Uri? capturedUri;
      final mockClient = MockClient((request) async {
        capturedUri = request.url;
        return http.Response(
          jsonEncode({
            'journal_entries': [
              {
                'id': 'j1',
                'symbol': 'SBIN',
                'signal': 'BUY',
                'entry_price': 800.0,
                'exit_price': 815.0,
                'qty': 10,
                'pnl': 140.0,
                'result': 'WIN',
                'strategy': null,
                'ai_score': null,
                'confidence': null,
                'scanner_score': null,
                'sector': null,
                'exit_reason': null,
                'is_paper_trading': true,
              },
            ],
            'total_count': 1,
          }),
          200,
        );
      });

      final repo = PaperTradingRepository(client: mockClient);
      final journal = await repo.getJournal();

      expect(
        capturedUri.toString(),
        '${ApiConfig.baseUrl}/paper-trading/journal',
      );
      expect(journal.totalCount, 1);
      expect(journal.journalEntries.first.symbol, 'SBIN');
      expect(journal.journalEntries.first.strategy, isNull);
      expect(journal.journalEntries.first.aiScore, isNull);
      expect(journal.journalEntries.first.confidence, isNull);
    },
  );

  test('5. getPerformance maps valid metrics', () async {
    Uri? capturedUri;
    final mockClient = MockClient((request) async {
      capturedUri = request.url;
      return http.Response(
        jsonEncode({
          'total_trades': 4,
          'closed_trades': 3,
          'open_trades': 1,
          'winning_trades': 2,
          'losing_trades': 1,
          'win_rate': 66.67,
          'loss_rate': 33.33,
          'profit_factor': 2.1,
          'expectancy': 150.0,
          'maximum_drawdown': -0.5,
          'is_paper_trading': true,
        }),
        200,
      );
    });

    final repo = PaperTradingRepository(client: mockClient);
    final perf = await repo.getPerformance();

    expect(
      capturedUri.toString(),
      '${ApiConfig.baseUrl}/paper-trading/performance',
    );
    expect(perf.totalTrades, 4);
    expect(perf.winRate, 66.67);
    expect(perf.profitFactor, 2.1);
    expect(perf.isPaperTrading, isTrue);
  });

  test(
    '6. HTTP 503 throws PaperTradingUnavailableException without leaking body',
    () async {
      const secretDetail = 'SENSITIVE_SQLITE_PATH_503';
      final mockClient = MockClient((request) async {
        return http.Response(jsonEncode({'detail': secretDetail}), 503);
      });

      final repo = PaperTradingRepository(client: mockClient);
      await expectLater(
        repo.getAccount(),
        throwsA(isA<PaperTradingUnavailableException>()),
      );

      final logs = capturedLogs.join('\n');
      expect(logs.contains(secretDetail), isFalse);
      expect(logs.contains('GET /paper-trading/account status=503'), isTrue);
    },
  );

  test(
    '7. Other non-2xx HTTP status codes (401/500) throw safe Exception without leaking headers/body',
    () async {
      const secretDetail = 'SECRET_AUTH_FAILURE_401';
      final mockClient = MockClient((request) async {
        return http.Response(
          jsonEncode({'detail': secretDetail}),
          401,
          headers: {'x-secret-token': 'secret_tok_999'},
        );
      });

      final repo = PaperTradingRepository(client: mockClient);
      await expectLater(repo.getPositions(), throwsA(isA<Exception>()));

      final logs = capturedLogs.join('\n');
      expect(logs.contains(secretDetail), isFalse);
      expect(logs.contains('secret_tok_999'), isFalse);
      expect(logs.contains('GET /paper-trading/positions status=401'), isTrue);
    },
  );

  test(
    '8. TimeoutException and network SocketException are handled safely',
    () async {
      final timeoutClient = MockClient((request) async {
        throw TimeoutException('secret_upstream_timeout_detail');
      });
      final timeoutRepo = PaperTradingRepository(client: timeoutClient);
      await expectLater(
        timeoutRepo.getJournal(),
        throwsA(predicate((e) => e.toString().contains('timed out'))),
      );
      expect(
        capturedLogs.join('\n').contains('secret_upstream_timeout_detail'),
        isFalse,
      );

      final networkClient = MockClient((request) async {
        throw const SocketException('secret_internal_host_unreachable');
      });
      final networkRepo = PaperTradingRepository(client: networkClient);
      await expectLater(
        networkRepo.getPerformance(),
        throwsA(isA<Exception>()),
      );
      expect(
        capturedLogs.join('\n').contains('secret_internal_host_unreachable'),
        isFalse,
      );
    },
  );

  test(
    '9. Invalid JSON and unexpected non-object JSON envelope throw safe FormatException wrapper',
    () async {
      final invalidJsonClient = MockClient((request) async {
        return http.Response('<html>bad gateway</html>', 200);
      });
      final repo1 = PaperTradingRepository(client: invalidJsonClient);
      await expectLater(repo1.getAccount(), throwsA(isA<Exception>()));

      final listEnvelopeClient = MockClient((request) async {
        return http.Response(jsonEncode([1, 2, 3]), 200);
      });
      final repo2 = PaperTradingRepository(client: listEnvelopeClient);
      await expectLater(repo2.getPositions(), throwsA(isA<Exception>()));
    },
  );

  test(
    '10. Injected client is not closed by repository across requests',
    () async {
      final inner = MockClient((request) async => http.Response('{}', 200));
      final trackingClient = _CloseTrackingClient(inner);
      final repo = PaperTradingRepository(client: trackingClient);

      await repo.getAccount();
      await repo.getPositions();
      await repo.getJournal();
      await repo.getPerformance();

      expect(trackingClient.closeCalled, isFalse);
    },
  );
}
