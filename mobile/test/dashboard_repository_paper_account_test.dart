import 'dart:convert';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/paper_trading_api_models.dart';
import 'package:mobile/data/repositories/dashboard_repository.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';

void main() {
  test(
    '1. Maps actual backend paper account keys accurately via PaperTradingRepository',
    () async {
      Uri? capturedUri;
      final mockClient = MockClient((request) async {
        capturedUri = request.url;
        return http.Response(
          jsonEncode({
            'starting_capital': 1000000.0,
            'virtual_capital': 1012500.0,
            'available_cash': 950000.0,
            'used_margin': 62500.0,
            'buying_power': 3800000.0,
            'realized_pnl': 10000.0,
            'unrealized_pnl': 2500.0,
            'daily_pnl': 12500.0,
            'total_equity': 1012500.0,
            'overall_return_pct': 1.25,
            'open_positions_count': 2,
            'closed_positions_count': 3,
            'is_paper_trading': true,
            'broker_order_placed': false,
          }),
          200,
        );
      });

      final repo = DashboardRepository(
        paperTradingRepository: PaperTradingRepository(client: mockClient),
      );
      final labels = await repo.fetchPaperAccountLabels();

      expect(capturedUri?.path.endsWith('/paper-trading/account'), isTrue);
      expect(labels.paperEquityLabel, '₹1012500.00 (Paper)');
      expect(labels.paperAvailableCashLabel, '₹950000.00');
      expect(labels.paperUsedMarginLabel, '₹62500.00');
      expect(labels.paperPnlLabel, '+₹12500.00 (+1.25%)');
      expect(labels.paperOpenPositionsLabel, '2 Paper');
    },
  );

  test(
    '2. Preserves explicit zero values as zero and negative P&L accurately',
    () async {
      final mockClient = MockClient((request) async {
        return http.Response(
          jsonEncode({
            'total_equity': 0.0,
            'available_cash': 0.0,
            'used_margin': 0.0,
            'daily_pnl': 0.0,
            'overall_return_pct': 0.0,
            'open_positions_count': 0,
            'is_paper_trading': true,
          }),
          200,
        );
      });

      final repo = DashboardRepository(
        paperTradingRepository: PaperTradingRepository(client: mockClient),
      );
      final labels = await repo.fetchPaperAccountLabels();

      expect(labels.paperEquityLabel, '₹0.00 (Paper)');
      expect(labels.paperAvailableCashLabel, '₹0.00');
      expect(labels.paperUsedMarginLabel, '₹0.00');
      expect(labels.paperPnlLabel, '+₹0.00 (+0.00%)');
      expect(labels.paperOpenPositionsLabel, '0 Paper');

      final negativeLabels = DashboardRepository.mapPaperAccountToLabels(
        const PaperAccountModel(
          totalEquity: 995000.0,
          dailyPnl: -5000.0,
          overallReturnPct: -0.5,
          isPaperTrading: true,
        ),
      );
      expect(negativeLabels.paperPnlLabel, '-₹5000.00 (-0.50%)');
    },
  );

  test(
    '3. Missing or null fields remain UNAVAILABLE without fabricated capital',
    () async {
      final mockClient = MockClient((request) async {
        return http.Response(jsonEncode({'is_paper_trading': true}), 200);
      });

      final repo = DashboardRepository(
        paperTradingRepository: PaperTradingRepository(client: mockClient),
      );
      final labels = await repo.fetchPaperAccountLabels();

      expect(labels.paperEquityLabel, 'UNAVAILABLE');
      expect(labels.paperAvailableCashLabel, 'UNAVAILABLE');
      expect(labels.paperUsedMarginLabel, 'UNAVAILABLE');
      expect(labels.paperPnlLabel, 'UNAVAILABLE');
      expect(labels.paperOpenPositionsLabel, 'UNAVAILABLE');
    },
  );

  test(
    '4. Legacy keys are ignored and never treated as current backend values',
    () async {
      final mockClient = MockClient((request) async {
        return http.Response(
          jsonEncode({
            'current_portfolio_value': 999999.0,
            'available_balance': 888888.0,
            'invested_amount': 111111.0,
            'total_pnl': 5555.0,
            'return_pct': 5.5,
            'is_paper_trading': true,
          }),
          200,
        );
      });

      final repo = DashboardRepository(
        paperTradingRepository: PaperTradingRepository(client: mockClient),
      );
      final labels = await repo.fetchPaperAccountLabels();

      expect(labels.paperEquityLabel, 'UNAVAILABLE');
      expect(labels.paperAvailableCashLabel, 'UNAVAILABLE');
      expect(labels.paperUsedMarginLabel, 'UNAVAILABLE');
      expect(labels.paperPnlLabel, 'UNAVAILABLE');
      expect(labels.paperOpenPositionsLabel, 'UNAVAILABLE');
    },
  );

  test(
    '5. HTTP 503 and non-2xx responses return UNAVAILABLE without fabricated values',
    () async {
      for (final status in [503, 500, 401]) {
        final mockClient = MockClient((request) async {
          return http.Response('{"detail":"unavailable"}', status);
        });

        final repo = DashboardRepository(
          paperTradingRepository: PaperTradingRepository(client: mockClient),
        );
        final labels = await repo.fetchPaperAccountLabels();

        expect(labels.paperEquityLabel, 'UNAVAILABLE');
        expect(labels.paperAvailableCashLabel, 'UNAVAILABLE');
        expect(labels.paperUsedMarginLabel, 'UNAVAILABLE');
        expect(labels.paperPnlLabel, 'UNAVAILABLE');
        expect(labels.paperOpenPositionsLabel, 'UNAVAILABLE');
      }
    },
  );

  test(
    '6. Rejects non-paper responses (is_paper_trading == false) to preserve live/paper separation',
    () {
      final labels = DashboardRepository.mapPaperAccountToLabels(
        const PaperAccountModel(
          totalEquity: 500000.0,
          availableCash: 400000.0,
          usedMargin: 100000.0,
          dailyPnl: 1200.0,
          overallReturnPct: 0.24,
          openPositionsCount: 1,
          isPaperTrading: false,
        ),
      );

      expect(labels.paperEquityLabel, 'UNAVAILABLE');
      expect(labels.paperAvailableCashLabel, 'UNAVAILABLE');
      expect(labels.paperUsedMarginLabel, 'UNAVAILABLE');
      expect(labels.paperPnlLabel, 'UNAVAILABLE');
      expect(labels.paperOpenPositionsLabel, 'UNAVAILABLE');
    },
  );

  test('7. Fails closed when is_paper_trading is null or missing', () async {
    final nullModelLabels = DashboardRepository.mapPaperAccountToLabels(
      const PaperAccountModel(
        totalEquity: 1000000.0,
        availableCash: 950000.0,
        usedMargin: 50000.0,
        dailyPnl: 1200.0,
        overallReturnPct: 0.12,
        openPositionsCount: 1,
        isPaperTrading: null,
      ),
    );
    expect(nullModelLabels.paperEquityLabel, 'UNAVAILABLE');
    expect(nullModelLabels.paperAvailableCashLabel, 'UNAVAILABLE');
    expect(nullModelLabels.paperUsedMarginLabel, 'UNAVAILABLE');
    expect(nullModelLabels.paperPnlLabel, 'UNAVAILABLE');
    expect(nullModelLabels.paperOpenPositionsLabel, 'UNAVAILABLE');

    final mockClient = MockClient((request) async {
      return http.Response(
        jsonEncode({
          'total_equity': 1000000.0,
          'available_cash': 950000.0,
          'used_margin': 50000.0,
          'daily_pnl': 1200.0,
          'overall_return_pct': 0.12,
          'open_positions_count': 1,
        }),
        200,
      );
    });
    final repo = DashboardRepository(
      paperTradingRepository: PaperTradingRepository(client: mockClient),
    );
    final missingFlagLabels = await repo.fetchPaperAccountLabels();
    expect(missingFlagLabels.paperEquityLabel, 'UNAVAILABLE');
    expect(missingFlagLabels.paperAvailableCashLabel, 'UNAVAILABLE');
    expect(missingFlagLabels.paperUsedMarginLabel, 'UNAVAILABLE');
    expect(missingFlagLabels.paperPnlLabel, 'UNAVAILABLE');
    expect(missingFlagLabels.paperOpenPositionsLabel, 'UNAVAILABLE');
  });

  test(
    '8. Preserves default zero-argument DashboardRepository() constructor compatibility',
    () {
      final defaultRepo = DashboardRepository();
      expect(defaultRepo, isA<DashboardRepository>());
    },
  );
}
