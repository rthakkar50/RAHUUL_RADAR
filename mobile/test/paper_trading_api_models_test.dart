import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/paper_trading_api_models.dart';

void main() {
  group('PaperAccountModel', () {
    test('parses all actual backend fields with int and double compatibility', () {
      final account = PaperAccountModel.fromJson({
        'starting_capital': 1000000,
        'virtual_capital': 1012500.5,
        'available_cash': 950000,
        'used_margin': 62500.5,
        'buying_power': 3800000,
        'realized_pnl': 12500.5,
        'unrealized_pnl': -450,
        'daily_pnl': 12050.5,
        'total_equity': 1012050.5,
        'overall_return_pct': 1.21,
        'open_positions_count': 1,
        'closed_positions_count': 2,
        'is_paper_trading': true,
        'broker_order_placed': false,
        'provider': 'paper',
        'timestamp': 1765290000.0,
      });

      expect(account.startingCapital, 1000000.0);
      expect(account.virtualCapital, 1012500.5);
      expect(account.availableCash, 950000.0);
      expect(account.usedMargin, 62500.5);
      expect(account.buyingPower, 3800000.0);
      expect(account.realizedPnl, 12500.5);
      expect(account.unrealizedPnl, -450.0);
      expect(account.dailyPnl, 12050.5);
      expect(account.totalEquity, 1012050.5);
      expect(account.overallReturnPct, 1.21);
      expect(account.openPositionsCount, 1);
      expect(account.closedPositionsCount, 2);
      expect(account.isPaperTrading, isTrue);
      expect(account.brokerOrderPlaced, isFalse);
    });

    test('missing account fields remain null without fake capital defaults', () {
      final account = PaperAccountModel.fromJson(<String, dynamic>{});

      expect(account.startingCapital, isNull);
      expect(account.virtualCapital, isNull);
      expect(account.availableCash, isNull);
      expect(account.usedMargin, isNull);
      expect(account.buyingPower, isNull);
      expect(account.realizedPnl, isNull);
      expect(account.unrealizedPnl, isNull);
      expect(account.dailyPnl, isNull);
      expect(account.totalEquity, isNull);
      expect(account.overallReturnPct, isNull);
      expect(account.openPositionsCount, isNull);
      expect(account.closedPositionsCount, isNull);
      expect(account.isPaperTrading, isNull);
      expect(account.brokerOrderPlaced, isNull);
    });

    test('preserves explicit numeric zero and handles non-finite numbers safely', () {
      final account = PaperAccountModel.fromJson({
        'starting_capital': 0,
        'used_margin': 0.0,
        'realized_pnl': double.nan,
        'unrealized_pnl': double.infinity,
        'daily_pnl': double.negativeInfinity,
        'open_positions_count': 0,
        'closed_positions_count': double.nan,
      });

      expect(account.startingCapital, 0.0);
      expect(account.usedMargin, 0.0);
      expect(account.openPositionsCount, 0);
      expect(account.realizedPnl, isNull);
      expect(account.unrealizedPnl, isNull);
      expect(account.dailyPnl, isNull);
      expect(account.closedPositionsCount, isNull);
    });
  });

  group('PaperPositionsResponseModel', () {
    test('parses open and closed collections with timezone-aware timestamps', () {
      final resp = PaperPositionsResponseModel.fromJson({
        'open_positions': [
          {
            'id': 'p_open_1',
            'symbol': 'INFY',
            'direction': 'BUY',
            'qty': 10,
            'entry_price': 1500,
            'cmp': 1525.5,
            'sl': 1450.0,
            'target': 1600.0,
            'target_1': 1550.0,
            'target_2': 1580.0,
            'target_3': 1600.0,
            'unrealized_pnl': 255.0,
            'used_margin': 15000.0,
            'charges': 18.5,
            'status': 'OPEN',
            'entry_time': '2026-12-09T09:30:00+05:30',
          },
        ],
        'closed_positions': [
          {
            'id': 'p_closed_1',
            'symbol': 'RELIANCE',
            'direction': 'BUY',
            'qty': 5,
            'entry_price': 1000.0,
            'exit_price': 1080.0,
            'realized_pnl': 390.0,
            'status': 'CLOSED',
            'entry_time': '2026-12-08T09:30:00Z',
            'exit_time': '2026-12-09T14:15:00Z',
          },
        ],
        'mtm': 255.0,
        'realized_pnl': 390.0,
        'unrealized_pnl': 255.0,
        'is_paper_trading': true,
      });

      expect(resp.openPositions, hasLength(1));
      expect(resp.closedPositions, hasLength(1));
      expect(resp.mtm, 255.0);
      expect(resp.realizedPnl, 390.0);
      expect(resp.unrealizedPnl, 255.0);
      expect(resp.isPaperTrading, isTrue);

      final open = resp.openPositions.first;
      expect(open.id, 'p_open_1');
      expect(open.symbol, 'INFY');
      expect(open.qty, 10);
      expect(open.cmp, 1525.5);
      expect(open.exitPrice, isNull);
      expect(open.exitTime, isNull);
      expect(open.entryTimeRaw, '2026-12-09T09:30:00+05:30');
      expect(open.entryTime, isNotNull);

      final closed = resp.closedPositions.first;
      expect(closed.id, 'p_closed_1');
      expect(closed.exitPrice, 1080.0);
      expect(closed.realizedPnl, 390.0);
      expect(closed.cmp, isNull);
      expect(closed.exitTime?.isUtc, isTrue);
    });

    test('handles empty collections and malformed timestamps without crashing', () {
      final resp = PaperPositionsResponseModel.fromJson({
        'open_positions': [
          {
            'id': 'p_bad_ts',
            'symbol': 'TCS',
            'entry_time': 'not-a-timestamp',
            'exit_time': 'invalid-date',
          },
        ],
        'closed_positions': <dynamic>[],
      });

      expect(resp.openPositions, hasLength(1));
      expect(resp.closedPositions, isEmpty);
      expect(resp.openPositions.first.entryTime, isNull);
      expect(resp.openPositions.first.entryTimeRaw, 'not-a-timestamp');
      expect(resp.openPositions.first.exitTime, isNull);
    });
  });

  group('PaperJournalResponseModel', () {
    test('parses actual DB entries and keeps null metadata as null', () {
      final resp = PaperJournalResponseModel.fromJson({
        'journal_entries': [
          {
            'id': 'j1',
            'symbol': 'SBIN',
            'signal': 'BUY',
            'entry_price': 800.0,
            'exit_price': 820.0,
            'sl': 780.0,
            'target': 840.0,
            'qty': 10,
            'pnl': 190.5,
            'trade_date': '2026-12-09',
            'result': 'WIN',
            'exit_reason': null,
            'strategy': null,
            'ai_score': null,
            'confidence': null,
            'scanner_score': null,
            'sector': null,
            'is_paper_trading': true,
          },
        ],
        'total_count': 1,
        'extra_server_field': 'ignored_safely',
      });

      expect(resp.totalCount, 1);
      expect(resp.journalEntries, hasLength(1));
      final entry = resp.journalEntries.first;
      expect(entry.id, 'j1');
      expect(entry.symbol, 'SBIN');
      expect(entry.pnl, 190.5);
      expect(entry.isPaperTrading, isTrue);
      expect(entry.strategy, isNull);
      expect(entry.aiScore, isNull);
      expect(entry.confidence, isNull);
      expect(entry.scannerScore, isNull);
      expect(entry.sector, isNull);
      expect(entry.exitReason, isNull);
    });

    test('empty journal response produces empty list without fabricated trades', () {
      final resp = PaperJournalResponseModel.fromJson({
        'journal_entries': <dynamic>[],
        'total_count': 0,
      });
      expect(resp.journalEntries, isEmpty);
      expect(resp.totalCount, 0);
    });
  });

  group('PaperPerformanceModel', () {
    test('parses genuine statistics and leaves missing analytics unavailable', () {
      final perf = PaperPerformanceModel.fromJson({
        'total_trades': 3,
        'closed_trades': 2,
        'open_trades': 1,
        'winning_trades': 2,
        'losing_trades': 0,
        'win_rate': 100.0,
        'loss_rate': 0.0,
        'profit_factor': 500.0,
        'average_winner': 250.0,
        'average_loser': 0.0,
        'expectancy': 250.0,
        'maximum_drawdown': 0.0,
        'sharpe_ratio': 1.5,
        'sortino_ratio': 1.8,
        'largest_winner': 300.0,
        'largest_loser': 0.0,
        'is_paper_trading': true,
      });

      expect(perf.totalTrades, 3);
      expect(perf.closedTrades, 2);
      expect(perf.openTrades, 1);
      expect(perf.winRate, 100.0);
      expect(perf.lossRate, 0.0);
      expect(perf.isPaperTrading, isTrue);

      final missing = PaperPerformanceModel.fromJson(<String, dynamic>{});
      expect(missing.totalTrades, isNull);
      expect(missing.winRate, isNull);
      expect(missing.profitFactor, isNull);
      expect(missing.isPaperTrading, isNull);
    });
  });
}
