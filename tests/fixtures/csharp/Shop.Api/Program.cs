using Shop.Api.Graph;
using Shop.Application.Billing;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddScoped<IInvoiceService, EmailInvoiceService>();
builder.Services.AddGraphQLServer().AddMutationType<Mutation>();
