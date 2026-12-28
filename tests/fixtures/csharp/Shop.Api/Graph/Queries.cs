using Shop.Application.Orders;

namespace Shop.Api.Graph;

[QueryType]
public static class OrderQueries
{
    public static Task<Order> GetOrderAsync(Guid id, [Service] IOrderService orders) => orders.FindAsync(id);

    [GraphQLName("recentOrders")]
    public static Task<Order[]> LoadRecent(IOrderService orders) => orders.ListAsync();
}
