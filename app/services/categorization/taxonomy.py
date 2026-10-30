"""The eight categories and their subcategories, as the app offers them.

The one place the backend says which subcategory belongs to which category.
Used wherever a subcategory is proposed rather than looked up: the backup
engine's prompt and validator, and the review screen's alternatives.
"""

# The app's subcategory pickers (App/mycents_app/lib/models/category.dart) —
# keep the two identical, so the model is only ever asked for, and only ever
# allowed, what a user could pick themselves. It began as a copy of the
# engine's training taxonomy (engine/train/categorize_prompts.CATEGORIES) and
# differs in one place: Food & Dining also has "Meat & seafood", for a cooked
# shrimp or pork dish, which the trained model's taxonomy does not.
TAXONOMY: dict[str, list[str]] = {
    "Food & Dining": [
        "Restaurants", "Fast food", "Coffee & café", "Street food",
        "Food delivery", "Bakery & desserts", "Drinks & beverages",
        "Meat & seafood",
    ],
    "Groceries": [
        "Fresh produce", "Meat & seafood", "Dairy & eggs", "Snacks & sweets",
        "Instant & frozen", "Condiments & cooking", "Household supplies",
    ],
    "Transport": [
        "Public transit", "Ride-hailing", "Fuel & parking",
        "Vehicle maintenance", "Tolls & expressway",
    ],
    "Shopping": [
        "Clothing & shoes", "Electronics & gadgets", "Beauty & cosmetics",
        "Home & furniture", "Books & stationery", "Gifts",
    ],
    "Health & Wellness": [
        "Pharmacy & medicine", "Personal care", "Doctor & clinic", "Dental",
        "Fitness & gym", "Supplements & vitamins",
    ],
    "Bills & Utilities": [
        "Electricity", "Water", "Internet & phone", "Rent & housing",
        "Insurance", "Subscriptions",
    ],
    "Entertainment": [
        "Movies & cinema", "Streaming services", "Games & gaming",
        "Events & concerts", "Hobbies", "Social & nightlife",
    ],
    "Education": [
        "Tuition & fees", "Courses & workshops", "Books & materials",
        "Software & tools",
    ],
}
