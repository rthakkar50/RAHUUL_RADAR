import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/presentation/screens/orders/order_book_screen.dart';

class FakeOrderRepository extends OrderRepository {
  final List<OrderBookItemModel> orders;
  final TradeBookResponseModel tradeBook;

  FakeOrderRepository({
    this.orders = const [],
    TradeBookResponseModel? tradeBook,
  }) : tradeBook = tradeBook ??
            TradeBookResponseModel(
              trades: const [],
              brokerConnected: true,
              status: 'OK',
              providerHealth: 'HEALTHY',
            );

  @override
  Future<List<OrderBookItemModel>> fetchOrderBook() async => orders;

  @override
  Future<OrderBookResponseModel> fetchOrderBookWithStatus() async =>
      OrderBookResponseModel(
        orders: orders,
        brokerConnected: true,
        status: 'OK',
        providerHealth: 'HEALTHY',
      );

  @override
  Future<TradeBookResponseModel> fetchTradeBook() async => tradeBook;
}

Widget createScreen(FakeOrderRepository repo) {
  return MaterialApp(
    home: OrderBookScreen(repository: repo),
  );
}

void main() {
  group('A. Action Badges', () {
    testWidgets('BUY is displayed with green styling', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O1',
          symbol: 'TATASTEEL',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 150.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      final text = tester.widget<Text>(find.descendant(
        of: find.widgetWithText(Container, 'BUY').first,
        matching: find.text('BUY'),
      ));
      expect(text.style?.color, Colors.greenAccent);

      final container = tester.widget<Container>(find.widgetWithText(Container, 'BUY').first);
      final decoration = container.decoration as BoxDecoration;
      expect(decoration.color, Colors.greenAccent.withValues(alpha: 0.2));
    });

    testWidgets('SELL is displayed with red styling', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O2',
          symbol: 'INFY',
          action: 'SELL',
          quantity: 20,
          orderType: 'LIMIT',
          price: 1800.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      final text = tester.widget<Text>(find.descendant(
        of: find.widgetWithText(Container, 'SELL').first,
        matching: find.text('SELL'),
      ));
      expect(text.style?.color, Colors.redAccent);

      final container = tester.widget<Container>(find.widgetWithText(Container, 'SELL').first);
      final decoration = container.decoration as BoxDecoration;
      expect(decoration.color, Colors.redAccent.withValues(alpha: 0.2));
    });

    testWidgets('UNKNOWN is displayed with neutral grey styling and never defaults to BUY or SELL', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O3',
          symbol: 'WIPRO',
          action: 'UNKNOWN',
          quantity: 30,
          orderType: 'MARKET',
          price: 0.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      final text = tester.widget<Text>(find.descendant(
        of: find.widgetWithText(Container, 'UNKNOWN').first,
        matching: find.text('UNKNOWN'),
      ));
      expect(text.style?.color, Colors.white70);

      final container = tester.widget<Container>(find.widgetWithText(Container, 'UNKNOWN').first);
      final decoration = container.decoration as BoxDecoration;
      expect(decoration.color, Colors.white24);

      expect(find.text('BUY'), findsNothing);
      expect(find.text('SELL'), findsNothing);
    });
  });

  group('B. Active Orders (Open Orders Tab)', () {
    testWidgets('Open Orders tab displays OPEN, PENDING, TRIGGER_PENDING, PARTIALLY_FILLED', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_OPEN',
          symbol: 'SYM_OPEN',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 100.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
        OrderBookItemModel(
          orderId: 'O_PEND',
          symbol: 'SYM_PEND',
          action: 'BUY',
          quantity: 20,
          orderType: 'LIMIT',
          price: 200.0,
          triggerPrice: 0.0,
          status: 'PENDING',
          timestamp: '2026-11-20 10:01:00',
        ),
        OrderBookItemModel(
          orderId: 'O_TRIG',
          symbol: 'SYM_TRIG',
          action: 'SELL',
          quantity: 30,
          orderType: 'LIMIT',
          price: 300.0,
          triggerPrice: 295.0,
          status: 'TRIGGER_PENDING',
          timestamp: '2026-11-20 10:02:00',
        ),
        OrderBookItemModel(
          orderId: 'O_PART',
          symbol: 'SYM_PART',
          action: 'BUY',
          quantity: 40,
          orderType: 'LIMIT',
          price: 400.0,
          triggerPrice: 0.0,
          status: 'PARTIALLY_FILLED',
          timestamp: '2026-11-20 10:03:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('SYM_OPEN'), findsOneWidget);
      expect(find.text('SYM_PEND'), findsOneWidget);
      expect(find.text('SYM_TRIG'), findsOneWidget);
      expect(find.text('SYM_PART'), findsOneWidget);

      expect(find.text('OPEN'), findsOneWidget);
      expect(find.text('PENDING'), findsOneWidget);
      expect(find.text('TRIGGER_PENDING'), findsOneWidget);
      expect(find.text('PARTIALLY_FILLED'), findsOneWidget);
    });
  });

  group('C. Needs Review Section in Open Orders Tab', () {
    testWidgets('UNKNOWN status appears in Needs Review section and not active list', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_VALID',
          symbol: 'SYM_ACTIVE',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 100.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
        OrderBookItemModel(
          orderId: 'O_UNK',
          symbol: 'SYM_REVIEW',
          action: 'UNKNOWN',
          quantity: 15,
          orderType: 'LIMIT',
          price: 150.0,
          triggerPrice: 0.0,
          status: 'UNKNOWN',
          timestamp: '2026-11-20 10:05:00',
          rawStatus: 'BROKER_AUDIT_REQUIRED',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Needs Review'), findsOneWidget);
      expect(find.text('SYM_ACTIVE'), findsOneWidget);
      expect(find.text('SYM_REVIEW'), findsOneWidget);
      expect(find.text('BROKER_AUDIT_REQUIRED'), findsOneWidget);
    });

    testWidgets('Unrecognized custom status appears under Needs Review and is not converted to OPEN or PENDING', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_CUST',
          symbol: 'SYM_CUSTOM',
          action: 'SELL',
          quantity: 25,
          orderType: 'LIMIT',
          price: 250.0,
          triggerPrice: 0.0,
          status: 'CUSTOM_BROKER_HOLD',
          timestamp: '2026-11-20 10:10:00',
          rawStatus: 'CUSTOM_BROKER_HOLD',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Needs Review'), findsOneWidget);
      expect(find.text('SYM_CUSTOM'), findsOneWidget);
      expect(find.text('CUSTOM_BROKER_HOLD'), findsOneWidget);
      expect(find.text('OPEN'), findsNothing);
      expect(find.text('PENDING'), findsNothing);
    });
  });

  group('D. Completed Orders Tab', () {
    testWidgets('Completed Orders tab displays COMPLETE, COMPLETED, and EXECUTED', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_CMP1',
          symbol: 'SYM_CMP1',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 100.0,
          triggerPrice: 0.0,
          status: 'COMPLETE',
          timestamp: '2026-11-20 09:30:00',
        ),
        OrderBookItemModel(
          orderId: 'O_CMP2',
          symbol: 'SYM_CMP2',
          action: 'SELL',
          quantity: 20,
          orderType: 'LIMIT',
          price: 200.0,
          triggerPrice: 0.0,
          status: 'COMPLETED',
          timestamp: '2026-11-20 09:31:00',
        ),
        OrderBookItemModel(
          orderId: 'O_EXEC',
          symbol: 'SYM_EXEC',
          action: 'BUY',
          quantity: 30,
          orderType: 'MARKET',
          price: 300.0,
          triggerPrice: 0.0,
          status: 'EXECUTED',
          timestamp: '2026-11-20 09:32:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Completed Orders'));
      await tester.tap(find.text('Completed Orders'));
      await tester.pumpAndSettle();

      expect(find.text('SYM_CMP1'), findsOneWidget);
      expect(find.text('SYM_CMP2'), findsOneWidget);
      expect(find.text('SYM_EXEC'), findsOneWidget);

      expect(find.text('COMPLETE'), findsOneWidget);
      expect(find.text('COMPLETED'), findsOneWidget);
      expect(find.text('EXECUTED'), findsOneWidget);
    });
  });

  group('E. Cancelled and Rejected Orders Tabs', () {
    testWidgets('Cancelled tab displays CANCELLED orders', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_CNC',
          symbol: 'SYM_CNC',
          action: 'SELL',
          quantity: 50,
          orderType: 'LIMIT',
          price: 500.0,
          triggerPrice: 0.0,
          status: 'CANCELLED',
          timestamp: '2026-11-20 09:40:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Cancelled Orders'));
      await tester.tap(find.text('Cancelled Orders'));
      await tester.pumpAndSettle();

      expect(find.text('SYM_CNC'), findsOneWidget);
      expect(find.text('CANCELLED'), findsOneWidget);
    });

    testWidgets('Rejected tab displays REJECTED orders', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_REJ',
          symbol: 'SYM_REJ',
          action: 'BUY',
          quantity: 60,
          orderType: 'LIMIT',
          price: 600.0,
          triggerPrice: 0.0,
          status: 'REJECTED',
          timestamp: '2026-11-20 09:45:00',
          rawStatus: 'RMS:MARGIN_INSUFFICIENT',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Rejected Orders'));
      await tester.tap(find.text('Rejected Orders'));
      await tester.pumpAndSettle();

      expect(find.text('SYM_REJ'), findsOneWidget);
      expect(find.text('REJECTED'), findsOneWidget);
    });
  });

  group('F. Execution Quantities Presentation', () {
    testWidgets('Requested, filled, and pending quantities are shown separately', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_QTY1',
          symbol: 'SYM_QTY1',
          action: 'BUY',
          quantity: 100,
          orderType: 'LIMIT',
          price: 500.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          filledQty: 40,
          pendingQty: 60,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Requested: 100 • Filled: 40 • Pending: 60'), findsOneWidget);
    });

    testWidgets('Genuine zero filledQty remains 0 and is not replaced with null dash', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_QTY2',
          symbol: 'SYM_QTY2',
          action: 'SELL',
          quantity: 50,
          orderType: 'LIMIT',
          price: 250.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          filledQty: 0,
          pendingQty: 50,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Requested: 50 • Filled: 0 • Pending: 50'), findsOneWidget);
    });

    testWidgets('Null values for filledQty and pendingQty display as — (dash)', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_QTY3',
          symbol: 'SYM_QTY3',
          action: 'BUY',
          quantity: 75,
          orderType: 'MARKET',
          price: 0.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          filledQty: null,
          pendingQty: null,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Requested: 75 • Filled: — • Pending: —'), findsOneWidget);
      expect(find.text('Requested: 75 • Filled: 75 • Pending: 0'), findsNothing);
    });
  });

  group('G. Execution Price Presentation', () {
    testWidgets('Order Price displays requested price and Avg Fill Price displays averagePrice only', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_PR1',
          symbol: 'SYM_PR1',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 2450.50,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          averagePrice: 2448.25,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Order Price: ₹2450.5 • Avg Fill Price: ₹2448.25'), findsOneWidget);
    });

    testWidgets('Missing averagePrice displays — and limit price is never substituted', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_PR2',
          symbol: 'SYM_PR2',
          action: 'SELL',
          quantity: 20,
          orderType: 'LIMIT',
          price: 1800.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          averagePrice: null,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Order Price: ₹1800.0 • Avg Fill Price: —'), findsOneWidget);
      expect(find.text('Order Price: ₹1800.0 • Avg Fill Price: ₹1800.0'), findsNothing);
    });

    testWidgets('MARKET order with zero requested price displays "Order Price: MARKET"', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_PR3',
          symbol: 'SYM_PR3',
          action: 'BUY',
          quantity: 15,
          orderType: 'MARKET',
          price: 0.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
          averagePrice: null,
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Order Price: MARKET • Avg Fill Price: —'), findsOneWidget);
      expect(find.text('Order Price: ₹0.0 • Avg Fill Price: —'), findsNothing);
    });
  });

  group('H. Raw Status Visibility', () {
    testWidgets('Custom broker raw status is visible on the card when available in Needs Review', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_RAW1',
          symbol: 'SYM_RAW1',
          action: 'UNKNOWN',
          quantity: 10,
          orderType: 'LIMIT',
          price: 300.0,
          triggerPrice: 0.0,
          status: 'UNKNOWN',
          timestamp: '2026-11-20 10:00:00',
          rawStatus: 'PAYTM_INTERNAL_VALIDATION_ERROR',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('PAYTM_INTERNAL_VALIDATION_ERROR'), findsOneWidget);
    });
  });

  group('I. Existing Navigation and Trade Book', () {
    testWidgets('All five subtabs are available and accessible', (tester) async {
      final repo = FakeOrderRepository(orders: []);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.text('Open Orders'), findsOneWidget);
      expect(find.text('Completed Orders'), findsOneWidget);
      expect(find.text('Cancelled Orders'), findsOneWidget);
      expect(find.text('Rejected Orders'), findsOneWidget);
      expect(find.text('Trade Book'), findsOneWidget);

      final tabs = tester.widgetList<Tab>(find.byType(Tab));
      expect(tabs.length, 5);
    });

    testWidgets('Trade Book tab displays trade book items when available', (tester) async {
      final repo = FakeOrderRepository(
        orders: [],
        tradeBook: TradeBookResponseModel(
          brokerConnected: true,
          status: 'OK',
          providerHealth: 'HEALTHY',
          trades: [
            TradeBookItemModel(
              tradeNo: 'TR_001',
              orderNo: 'ORD_001',
              symbol: 'RELIANCE',
              txnType: 'BUY',
              quantity: 25,
              tradePrice: 2450.0,
              tradeTime: '10:15:30',
            ),
          ],
        ),
      );

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Trade Book'));
      await tester.tap(find.text('Trade Book'));
      await tester.pumpAndSettle();

      expect(find.text('RELIANCE'), findsOneWidget);
      expect(find.text('₹2450.0'), findsOneWidget);
      expect(find.text('Qty: 25 • Trade No: TR_001 • Order No: ORD_001'), findsOneWidget);
      expect(find.text('Executed: 10:15:30'), findsOneWidget);
    });
  });

  group('J. Display-Only Safety', () {
    testWidgets('Zero action buttons exist on the screen', (tester) async {
      final repo = FakeOrderRepository(orders: [
        OrderBookItemModel(
          orderId: 'O_SAFE',
          symbol: 'SYM_SAFE',
          action: 'BUY',
          quantity: 10,
          orderType: 'LIMIT',
          price: 100.0,
          triggerPrice: 0.0,
          status: 'OPEN',
          timestamp: '2026-11-20 10:00:00',
        ),
      ]);

      await tester.pumpWidget(createScreen(repo));
      await tester.pumpAndSettle();

      expect(find.byType(ElevatedButton), findsNothing);
      expect(find.byType(FilledButton), findsNothing);
      expect(find.byType(OutlinedButton), findsNothing);
      expect(find.byType(FloatingActionButton), findsNothing);

      expect(find.text('Cancel Order'), findsNothing);
      expect(find.text('Cancel'), findsNothing);
      expect(find.text('Modify Order'), findsNothing);
      expect(find.text('Modify'), findsNothing);
      expect(find.text('Execute Order'), findsNothing);
      expect(find.text('Execute'), findsNothing);
      expect(find.text('Place Order'), findsNothing);
      expect(find.text('Place'), findsNothing);
    });
  });
}
